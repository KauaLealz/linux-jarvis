"""The ACP connection to Claude Code and its sessions (plan 1668-1744, 2621-2635).

jarvisd keeps one ACP connection to the ``claude-agent-acp`` adapter and opens three kinds
of session on it:

============  ======================  ==========================================  ===========
kind          model                   tools                                       lifetime
============  ======================  ==========================================  ===========
conversation  sonnet, effort low      the 11 tools, WebSearch/WebFetch/ToolSearch, open; new
                                      the user's MCP servers                      after 30 min
look          haiku                   none                                        closed after
review        haiku                   memory tools only                           closed after
============  ======================  ==========================================  ===========

Every session: systemPrompt override, ``settingSources: []``, ``strictMcpConfig`` (only the
servers declared in ``session/new``; claude.ai connectors are off by the adapter's
environment, adapter.py), a title (no extra Claude call
to name it), config option ``mode=default`` (the adapter otherwise takes the user's
``defaultMode``, docs/dev/libraries-claude.md section 2). One-shot sessions also set
``persistSession: false`` and end with ``session/close``.

Failures: 10 s without any update -> ``BrainError("silent")`` (the turn warns and retries);
the adapter process ends -> reconnect within 3 s; a logged-out account -> an error whose fix
is ``claude auth login``. Owner: core (K03).
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import logging
import os
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from acp import PROTOCOL_VERSION, Client, RequestError, spawn_agent_process
from acp.schema import (
    AcpMcpServer,
    AgentMessageChunk,
    AgentThoughtChunk,
    AllowedOutcome,
    ClientCapabilities,
    DeniedOutcome,
    Implementation,
    InitialSessionConfigOption2,
    RequestPermissionResponse,
    SystemPrompt,
    TextContentBlock,
    ToolCallProgress,
    ToolCallStart,
)

from linux_jarvis import brand
from linux_jarvis.core.api import Quota
from linux_jarvis.core.bridge import JARVIS_SERVER, McpBridge, Route, ToolStats
from linux_jarvis.core.events import ClaudeStateChanged, EventBus, QuotaUpdate
from linux_jarvis.core.models import quota_from_pools
from linux_jarvis.core.strings import err
from linux_jarvis.errors import JarvisError
from linux_jarvis.i18n import t
from linux_jarvis.policy.types import RequestContext

log = logging.getLogger(__name__)

SessionKind = Literal["conversation", "look", "review", "summary"]
State = Literal["starting", "ready", "busy", "offline", "logged_out", "missing"]

SILENCE = 10.0  # seconds without any answer (plan 2623)
RECONNECT_WITHIN = 3.0  # plan 2629
INIT_TIMEOUT = 20.0
SESSION_TIMEOUT = 20.0
BUILTIN_TOOLS = ("WebSearch", "WebFetch", "ToolSearch")
LOG_DAYS = 7  # adapter logs (acp-*.log, agent.log) are kept 7 days, like the technical log (plan 2656)


def idle_clock() -> float:
    """Seconds for the conversation's idle rule. CLOCK_BOOTTIME keeps counting while the PC is
    suspended; ``time.monotonic`` does not, so a night suspended looked like seconds."""
    return time.clock_gettime(time.CLOCK_BOOTTIME)


class BrainError(Exception):
    """A failure talking to Claude. ``error`` is what the user reads."""

    def __init__(self, kind: str, error: JarvisError) -> None:
        super().__init__(f"{kind}: {error.what}")
        self.kind = kind  # missing, start, logged_out, silent, died, quota, acp
        self.error = error


@dataclass(frozen=True)
class ToolEvent:
    id: str
    title: str
    kind: str
    status: str  # pending, in_progress, completed, failed


@dataclass
class Sink:
    """Where one prompt's updates go."""

    on_text: Callable[[str], None]
    on_tool: Callable[[ToolEvent], None] = lambda _e: None


@dataclass
class Session:
    kind: SessionKind
    id: str
    model: str
    server_names: tuple[str, ...]
    generation: int
    opened: float = field(default_factory=time.monotonic)
    last_used: float = field(default_factory=idle_clock)
    external_text: bool = False  # the conversation read someone else's text (until it restarts)
    sink: Sink | None = None
    last_activity: float = 0.0
    tool_titles: dict[str, str] = field(default_factory=dict)
    tools_running: set[str] = field(default_factory=set)
    title: str = ""
    tool_calls: int = 0  # tools/call requests the bridge ran during the current prompt
    rules: str = ""  # rules.md text in this session's instructions (the turn restarts it on a change)


class _Client(Client):
    """The client side of ACP: routes the adapter's calls into the brain."""

    def __init__(self, brain: AcpBrain) -> None:
        self.brain = brain

    async def session_update(self, session_id: str, update: Any, **kwargs: Any) -> None:
        self.brain._on_update(session_id, update)

    async def request_permission(
        self, session_id: str, tool_call: Any, options: list[Any], **kwargs: Any
    ) -> RequestPermissionResponse:
        return self.brain._permission(session_id, tool_call, options)

    async def mcp_message(
        self,
        server_id: str,
        request_id: str,
        method: str,
        params: dict[str, Any] | None = None,
        session_id: str | None = None,
        tool_call_id: str | None = None,
        **kwargs: Any,
    ) -> Any:
        return await self.brain.bridge.handle(server_id, method, params, session_id)

    async def quota_status_update(self, pools: list[Any], **kwargs: Any) -> None:
        self.brain._set_quota(pools)

    async def auth_status_update(self, state: str, accounts: list[Any] | None = None, **kwargs: Any) -> None:
        self.brain._set_auth(state, accounts)

    async def ext_notification(self, method: str, params: dict[str, Any]) -> None:
        return None

    async def ext_method(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        return {}

    # Not advertised in ClientCapabilities, so the adapter never calls these.
    async def write_text_file(self, *args: Any, **kwargs: Any) -> Any:
        raise RequestError.method_not_found("fs/write_text_file")

    async def read_text_file(self, *args: Any, **kwargs: Any) -> Any:
        raise RequestError.method_not_found("fs/read_text_file")

    async def create_terminal(self, *args: Any, **kwargs: Any) -> Any:
        raise RequestError.method_not_found("terminal/create")

    async def terminal_output(self, *args: Any, **kwargs: Any) -> Any:
        raise RequestError.method_not_found("terminal/output")

    async def release_terminal(self, *args: Any, **kwargs: Any) -> Any:
        raise RequestError.method_not_found("terminal/release")

    async def wait_for_terminal_exit(self, *args: Any, **kwargs: Any) -> Any:
        raise RequestError.method_not_found("terminal/wait_for_exit")

    async def kill_terminal(self, *args: Any, **kwargs: Any) -> Any:
        raise RequestError.method_not_found("terminal/kill")

    async def create_elicitation(self, *args: Any, **kwargs: Any) -> Any:
        raise RequestError.method_not_found("elicitation/create")

    async def complete_elicitation(self, *args: Any, **kwargs: Any) -> None:
        return None

    def on_connect(self, conn: Any) -> None:
        return None


def _account_kind(accounts: list[Any] | None) -> str | None:
    for acc in accounts or []:
        meta = getattr(acc, "field_meta", None) or {}
        kind = (meta.get("claudeCode") or {}).get("kind")
        if kind:
            return str(kind)
    return None


class AcpBrain:
    def __init__(
        self,
        *,
        bus: EventBus,
        bridge: McpBridge,
        command: Callable[[], list[str] | None],
        env: Callable[[], dict[str, str]],
        cwd: Path,
        log_dir: Path,
        missing_hint: str = "",
        version: str = "dev",
    ) -> None:
        self.bus = bus
        self.bridge = bridge
        self._command = command
        self._env = env
        self.cwd = cwd
        self.log_dir = log_dir
        self.log_file = log_dir / "acp.log"  # today's file once connected (_open_log)
        self.missing_hint = missing_hint
        self.version = version
        self.silence = SILENCE
        self.state: State = "starting"
        self.detail = ""
        self.account_kind: str | None = None
        self.quota = Quota(None, None)
        self.model_shown = ""
        self.on_reconnect: Callable[[], None] = lambda: None
        self._conn: Any = None
        self._proc: Any = None
        self._stack: contextlib.AsyncExitStack | None = None
        self._generation = 0
        self._dead = asyncio.Event()
        self._connect_lock = asyncio.Lock()
        self._sessions: dict[str, Session] = {}
        self._ids = itertools.count(1)
        self._monitor: asyncio.Task[None] | None = None
        self._reconnect_task: asyncio.Task[None] | None = None
        self._stopping = False
        self._log_fh: Any = None
        bridge.on_call = self._on_tool_call

    # ----------------------------------------------------------------- connection

    @property
    def connected(self) -> bool:
        return self._conn is not None and not self._dead.is_set()

    def _post_state(self) -> None:
        state = self.state if self.state in ("ready", "busy", "offline", "logged_out") else "offline"
        self.bus.post(ClaudeStateChanged(state=state, model=self.model_shown, detail=self.detail))  # type: ignore[arg-type]

    async def ensure(self) -> Any:
        """The live connection, connecting first when needed. Raises BrainError."""
        if self.connected:
            return self._conn
        async with self._connect_lock:
            if self.connected:
                return self._conn
            await self._connect()
            return self._conn

    async def _connect(self) -> None:
        cmd = self._command()
        if not cmd:
            self.state, self.detail = "missing", "claude-agent-acp"
            raise BrainError("missing", err("adapter_missing", path=self.missing_hint))
        await self._close_transport()
        self.state = "starting"
        stack = contextlib.AsyncExitStack()
        t0 = time.monotonic()
        try:
            self.log_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            self._log_fh = await asyncio.to_thread(self._open_log)
            conn, proc = await stack.enter_async_context(
                spawn_agent_process(
                    _Client(self),
                    cmd[0],
                    *cmd[1:],
                    env=self._env(),
                    cwd=str(self.cwd),
                    transport_kwargs={"stderr": self._log_fh.fileno()},
                    use_unstable_protocol=True,
                )
            )
            await asyncio.wait_for(
                conn.initialize(
                    protocol_version=PROTOCOL_VERSION,
                    client_capabilities=ClientCapabilities(),
                    client_info=Implementation(name=brand.SLUG, version=self.version),
                ),
                INIT_TIMEOUT,
            )
        except (OSError, TimeoutError, RequestError, ConnectionError) as exc:
            await stack.aclose()
            self.state, self.detail = "offline", type(exc).__name__
            self._post_state()
            raise BrainError("start", err("start", detail=self.detail, log=self.log_file)) from exc
        self._stack, self._conn, self._proc = stack, conn, proc
        self._generation += 1
        self._dead = asyncio.Event()
        self._monitor = asyncio.ensure_future(self._watch(proc, self._generation))
        log.info("claude adapter connected in %.2f s (pid %s)", time.monotonic() - t0, proc.pid)
        await self._check_auth()
        with contextlib.suppress(Exception):
            q = await asyncio.wait_for(conn.quota_status(), 5)
            self._set_quota(q.pools)

    async def refresh_quota(self) -> None:
        """Ask the adapter for the quota now (posts ``QuotaUpdate``). No-op while offline:
        the next connect asks anyway."""
        if not self.connected:
            return
        try:
            q = await asyncio.wait_for(self._conn.quota_status(), 5)
        except Exception:
            log.info("quota_status failed")
            return
        self._set_quota(q.pools)

    async def _check_auth(self) -> None:
        try:
            status = await asyncio.wait_for(self._conn.auth_status(), 10)
        except Exception:
            log.info("auth_status not available")
            self.state, self.detail = "ready", ""
            self._post_state()
            return
        self._set_auth(status.state, status.accounts)

    def _set_auth(self, state: str, accounts: list[Any] | None) -> None:
        if state == "unauthenticated":
            self.state, self.detail = "logged_out", ""
        else:
            self.account_kind = _account_kind(accounts) or self.account_kind
            if self.account_kind and self.account_kind != "account":
                log.warning("Claude Code uses %s billing, not the subscription", self.account_kind)
            self.state, self.detail = "ready", ""
        self._post_state()

    async def _watch(self, proc: Any, generation: int) -> None:
        code = await proc.wait()
        if generation != self._generation:
            return
        self._dead.set()
        for s in self._sessions.values():
            self.bridge.drop_session(s.id)
        self._sessions.clear()
        if self._stopping:
            return
        log.warning("claude adapter exited with code %s; reconnecting", code)
        self.state, self.detail = "offline", f"exit {code}"
        self._post_state()
        self._reconnect_task = asyncio.ensure_future(self._reconnect())

    async def _reconnect(self) -> None:
        delays = (0.2, 1.0, 1.5, 5.0, 10.0, 30.0)
        for attempt in itertools.count():
            if self._stopping:
                return
            await asyncio.sleep(delays[min(attempt, len(delays) - 1)])
            try:
                await self.ensure()
            except BrainError as exc:
                log.warning("reconnect failed: %s", exc.kind)
                if exc.kind == "missing":
                    return
                continue
            self.on_reconnect()
            return

    async def _close_transport(self) -> None:
        stack, self._stack = self._stack, None
        self._conn = None
        if stack is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(stack.aclose(), 5)
        if self._log_fh is not None:
            with contextlib.suppress(OSError):
                self._log_fh.close()
            self._log_fh = None

    def _open_log(self) -> Any:
        """Today's ``acp-YYYY-MM-DD.log`` for the adapter's stderr, after dropping what is
        older than 7 days. Runs at each connect, while no adapter is writing.

        shortcut: retention runs only when the adapter (re)connects, so a connection open for
        more than 7 days keeps writing one file; evolve to piping stderr through a
        TimedRotatingFileHandler if that shows up."""
        purge_logs(self.log_dir, days=LOG_DAYS)
        self.log_file = self.log_dir / f"acp-{time.strftime('%Y-%m-%d')}.log"
        fh = open(self.log_file, "ab")  # noqa: SIM115 - closed in _close_transport
        os.chmod(self.log_file, 0o600)
        return fh

    async def stop(self) -> None:
        self._stopping = True
        for task in (self._reconnect_task, self._monitor):
            if task is not None:
                task.cancel()
        for s in list(self._sessions.values()):
            if s.kind == "conversation":
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(self._conn.close_session(session_id=s.id), 1)
        self._sessions.clear()
        self._dead.set()
        await self._close_transport()

    def kill_for_test(self) -> None:
        """Simulate the adapter dying (tests and the failure drill)."""
        if self._proc is not None:
            with contextlib.suppress(ProcessLookupError):
                self._proc.kill()

    # ----------------------------------------------------------------- sessions

    async def open_session(
        self,
        kind: SessionKind,
        *,
        system: str,
        model: str,
        jarvis_tools: frozenset[str] | Literal["all"] | None,
        user_servers: list[str],
        request: Callable[[], RequestContext | None],
        persist: bool,
        title: str,
        effort: str = "low",
        builtin_tools: tuple[str, ...] = (),
    ) -> Session:
        conn = await self.ensure()
        if self.state == "logged_out":
            # The adapter reads the login again only when asked (no update arrives after
            # `claude auth login`), so ask before refusing.
            await self._check_auth()
        if self.state == "logged_out":
            raise BrainError("logged_out", err("logged_out"))
        n = next(self._ids)
        servers: list[AcpMcpServer] = []
        routes: list[tuple[str, Route]] = []
        names: list[str] = []
        if jarvis_tools is not None:
            sid = f"{JARVIS_SERVER}-{kind}-{n}"
            servers.append(AcpMcpServer(name=JARVIS_SERVER, server_id=sid, type="acp"))
            allowed = None if jarvis_tools == "all" else frozenset(jarvis_tools)
            routes.append((sid, Route(JARVIS_SERVER, "", request, allowed=allowed)))
            names.append(JARVIS_SERVER)
        for name in user_servers:
            if name == JARVIS_SERVER:
                continue  # shortcut: a user server named like us is skipped; rename it in mcp.json
            sid = f"mcp-{name}-{kind}-{n}"
            servers.append(AcpMcpServer(name=name, server_id=sid, type="acp"))
            routes.append((sid, Route(name, "", request, user=True)))
            names.append(name)
        # Routes must exist before session/new: the adapter lists tools while creating it.
        pending = f"pending-{kind}-{n}"
        for sid, route in routes:
            route.session_id = pending
            self.bridge.add(sid, route)
        options: dict[str, Any] = {
            "settingSources": [],
            # Only the servers declared here: no ~/.claude.json, .mcp.json or plugin MCPs
            # (claude.ai connectors are off by the adapter's environment, adapter.py).
            "strictMcpConfig": True,
            "title": title,
            "tools": list(builtin_tools),
            "allowedTools": [b for b in builtin_tools if b != "ToolSearch"] + [f"mcp__{x}" for x in names],
        }
        if not persist:
            options["persistSession"] = False
        try:
            resp = await asyncio.wait_for(
                conn.new_session(
                    cwd=str(self.cwd),
                    mcp_servers=servers,
                    system_prompt=SystemPrompt(mode="override", content=[TextContentBlock(type="text", text=system)]),
                    config_options=[
                        InitialSessionConfigOption2(config_id="mode", value="default"),
                        InitialSessionConfigOption2(config_id="model", value=model),
                        InitialSessionConfigOption2(config_id="effort", value=effort),
                    ],
                    claudeCode={"options": options},
                ),
                SESSION_TIMEOUT,
            )
        except BaseException as exc:
            self.bridge.drop_session(pending)
            if isinstance(exc, RequestError):
                raise self._map_error(exc) from exc
            if isinstance(exc, (TimeoutError, ConnectionError)):
                raise BrainError("silent", err("silent", seconds=int(SESSION_TIMEOUT))) from exc
            raise
        for _sid, route in routes:
            route.session_id = resp.session_id
        s = Session(kind, resp.session_id, model, tuple(names), self._generation, title=title)
        self._sessions[s.id] = s
        if kind == "conversation":
            self.model_shown = model
        log.info(
            "session %s opened (%s, %s, %d servers)", kind, model, "persist" if persist else "no persist", len(names)
        )
        return s

    def alive(self, s: Session | None) -> bool:
        return s is not None and s.id in self._sessions and s.generation == self._generation and self.connected

    async def set_model(self, s: Session, model: str) -> None:
        if s.model == model:
            return
        await asyncio.wait_for(self._conn.set_config_option(config_id="model", session_id=s.id, value=model), 10)
        s.model = model
        if s.kind == "conversation":
            self.model_shown = model

    async def close_session(self, s: Session) -> None:
        self._sessions.pop(s.id, None)
        self.bridge.drop_session(s.id)
        if self.connected:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self._conn.close_session(session_id=s.id), 3)

    # ----------------------------------------------------------------- prompts

    def cancel(self, s: Session) -> None:
        """Send session/cancel. Safe to call from any thread and more than once."""
        conn = self._conn
        if conn is None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        target = self.bus.loop

        def send() -> None:
            task = asyncio.ensure_future(conn.cancel(session_id=s.id))
            task.add_done_callback(lambda f: f.cancelled() or f.exception())

        if loop is target:
            send()
        else:
            target.call_soon_threadsafe(send)

    def tool_stats(self, s: Session) -> ToolStats:
        total = ToolStats()
        for st in self.bridge.stats_for(s.id):
            total.calls += st.calls
            total.failures += st.failures
            total.in_flight += st.in_flight
        return total

    async def prompt(self, s: Session, text: str, sink: Sink) -> str:
        """Run one prompt; returns the stop reason. Raises BrainError."""
        if not self.alive(s):
            raise BrainError("died", err("died"))
        conn = self._conn
        dead = self._dead
        self.bridge.reset_stats(s.id)
        s.tool_calls = 0
        s.sink, s.last_activity, s.last_used = sink, time.monotonic(), idle_clock()
        s.tools_running.clear()
        task = asyncio.ensure_future(conn.prompt(session_id=s.id, prompt=[TextContentBlock(type="text", text=text)]))
        dead_wait = asyncio.ensure_future(dead.wait())
        prev = self.state
        self.state = "busy" if self.state == "ready" else self.state
        try:
            while True:
                done, _ = await asyncio.wait({task, dead_wait}, timeout=0.25, return_when=asyncio.FIRST_COMPLETED)
                if task in done:
                    try:
                        resp = task.result()
                    except RequestError as exc:
                        raise self._map_error(exc) from exc
                    except (ConnectionError, EOFError) as exc:
                        raise BrainError("died", err("died")) from exc
                    if prev == "logged_out":  # the prompt ran, so the login is back
                        prev, self.state, self.detail = "ready", "ready", ""
                        self._post_state()
                    return str(resp.stop_reason)
                if dead_wait in done:
                    raise BrainError("died", err("died"))
                busy = s.tools_running or self.tool_stats(s).in_flight
                if not busy and time.monotonic() - s.last_activity > self.silence:
                    self.cancel(s)
                    with contextlib.suppress(BaseException):
                        await asyncio.wait_for(asyncio.shield(task), 2)
                    raise BrainError("silent", err("silent", seconds=f"{self.silence:g}"))
        finally:
            dead_wait.cancel()
            if not task.done():
                task.cancel()
            s.sink = None
            s.last_used = idle_clock()
            if self.state == "busy":
                self.state = prev if prev != "busy" else "ready"

    def _map_error(self, exc: RequestError) -> BrainError:
        if exc.code == -32003:
            resets = ""
            if self.quota.resets_at:
                from datetime import datetime

                with contextlib.suppress(ValueError):  # resets_at is UTC: say the local hour
                    local = datetime.fromisoformat(self.quota.resets_at).astimezone()
                    resets = t("core.resets_at", time=local.strftime("%H:%M"))
            return BrainError("quota", err("quota", resets=resets))
        if exc.code == -32000 or ("auth" in str(exc).lower() and "login" in str(exc).lower()):
            self.state = "logged_out"
            self._post_state()
            return BrainError("logged_out", err("logged_out"))
        return BrainError("acp", err("acp", detail=str(exc)[:200]))

    # ----------------------------------------------------------------- adapter callbacks

    def _on_update(self, session_id: str, update: Any) -> None:
        s = self._sessions.get(session_id)
        if s is None:
            return
        s.last_activity = time.monotonic()
        sink = s.sink
        if isinstance(update, AgentMessageChunk):
            content = update.content
            if isinstance(content, TextContentBlock) and sink is not None:
                sink.on_text(content.text)
        elif isinstance(update, (ToolCallStart, ToolCallProgress)):
            tid = update.tool_call_id
            if update.title:
                s.tool_titles[tid] = update.title
            status = update.status or ("pending" if isinstance(update, ToolCallStart) else "in_progress")
            if status in ("completed", "failed"):
                s.tools_running.discard(tid)
            else:
                s.tools_running.add(tid)
            if sink is not None:
                sink.on_tool(ToolEvent(tid, s.tool_titles.get(tid, ""), str(update.kind or ""), status))
        elif isinstance(update, AgentThoughtChunk):
            pass  # activity only

    def _on_tool_call(self, session_id: str) -> None:
        s = self._sessions.get(session_id)
        if s is not None:
            s.tool_calls += 1

    def _permission(self, session_id: str, tool_call: Any, options: list[Any]) -> RequestPermissionResponse:
        """Claude Code asks before a tool. Every tool a session may use is in ``allowedTools``
        and our servers decide inside tools/call (policy), so a request here is for something
        else (Bash, Edit, ...): refuse it.

        The one exception is a tool of a server declared for this session, named by the
        adapter in ``_meta.claudeCode.toolName`` (``mcp__<server>__<tool>``). The title and
        the input are written by the model, so they never count."""
        s = self._sessions.get(session_id)
        meta = getattr(tool_call, "field_meta", None) or {}
        cc = meta.get("claudeCode") if isinstance(meta, dict) else None
        name = str(cc.get("toolName") or "") if isinstance(cc, dict) else ""
        ok = s is not None and any(name.startswith(f"mcp__{server}__") for server in s.server_names)
        allow = next((o for o in options if getattr(o, "kind", "") == "allow_once"), None)
        log.info(
            "permission request for %s in %s session: %s",
            (name or "a built-in tool")[:80],
            s.kind if s else "unknown",
            "allowed" if ok and allow is not None else "denied",
        )
        if ok and allow is not None:
            return RequestPermissionResponse(outcome=AllowedOutcome(option_id=allow.option_id, outcome="selected"))
        return RequestPermissionResponse(outcome=DeniedOutcome(outcome="cancelled"))

    def _set_quota(self, pools: list[Any]) -> None:
        q = quota_from_pools(pools)
        if q is None:
            return
        self.quota = q
        resets = None
        if q.resets_at:
            from datetime import datetime

            with contextlib.suppress(ValueError):
                resets = datetime.fromisoformat(q.resets_at).timestamp()
        self.bus.post(QuotaUpdate(used_percent=q.used_percent or 0.0, resets_at=resets))


def purge_logs(log_dir: Path, *, days: int = LOG_DAYS, now: float | None = None) -> None:
    """Delete adapter log files older than ``days`` and drop old lines of ``agent.log``
    (the adapter starts each line with an ISO time). Never raises."""
    from datetime import UTC, datetime

    cutoff = (now if now is not None else time.time()) - days * 86400
    for old in log_dir.glob("acp*.log"):
        with contextlib.suppress(OSError):
            if old.stat().st_mtime < cutoff:
                old.unlink()
    agent = log_dir / "agent.log"
    try:
        lines = agent.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True)
    except OSError:
        return
    keep_from: int | None = None
    old_seen = False
    for i, line in enumerate(lines):
        try:
            at = datetime.fromisoformat(line.split(" ", 1)[0].replace("Z", "+00:00"))
        except ValueError:
            continue  # a continuation line (stack trace) follows its first line
        if (at if at.tzinfo else at.replace(tzinfo=UTC)).timestamp() >= cutoff:
            keep_from = i
            break
        old_seen = True
    if keep_from is None:
        keep_from = len(lines) if old_seen else 0  # no time found at all: leave the file alone
    if keep_from == 0:
        return
    with contextlib.suppress(OSError):
        tmp = agent.with_suffix(".log.tmp")
        tmp.write_text("".join(lines[keep_from:]), encoding="utf-8")
        os.chmod(tmp, 0o600)
        tmp.replace(agent)
