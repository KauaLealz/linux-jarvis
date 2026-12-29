"""The ``mcp`` backend: enabled servers, their tools, per-action permission and rules.

``call_tool`` never raises (plan 1794-1801): it classifies the call (classify.py), asks
``policy.authorize`` with an Action that carries the server, the tool and the arguments
without secrets, calls with the R4 retries, records the outcome, and marks the request
as having read outside text (plan 2605: text from an MCP is text from outside).
"""

from __future__ import annotations

import asyncio
import itertools
import json
import logging
from collections.abc import Callable, Mapping
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from linux_jarvis.core.events import Cancelled, EventBus, RequestStep
from linux_jarvis.errors import JarvisError
from linux_jarvis.i18n import t
from linux_jarvis.integrations.mcp.api import McpServerInfo, McpTool
from linux_jarvis.paths import Paths
from linux_jarvis.policy.types import Action, Category, Outcome, PolicyEngine, RequestContext
from linux_jarvis.tools import runtime
from linux_jarvis.tools.result import ToolResult, fail, from_error, ok, shorten

from . import classify, config, rules
from .client import PAUSE_AFTER_DOWN, Connection

if TYPE_CHECKING:
    import mcp_types

log = logging.getLogger(__name__)

MAX_FIELDS = 6  # reads only: a change, sensitive or user-only question shows every argument
MAX_VALUE = 80  # reads and the one-line summary only: a question that changes shows whole values
#: Argument names whose value is a secret whatever it looks like. Narrower than
#: config.SECRET_WORDS on purpose: an issue ``key`` or a ``session`` id is real data the
#: user must see in the question (plan 2574).
SECRET_ARG_WORDS = frozenset(
    "password passwd pwd token secret apikey authorization bearer cookie credential credentials jwt".split()  # noqa: SIM905
)


def _secret_arg(key: str) -> bool:
    ws = config.words(key)
    return bool(set(ws) & SECRET_ARG_WORDS) or any(a == "api" and b == "key" for a, b in itertools.pairwise(ws))


def summarize_args(
    args: Mapping[str, Any], redact: Callable[[str], str], *, limit: int | None = None, cut: bool = True
) -> dict[str, str]:
    """Arguments safe to show and log: secrets become ***, long values are cut with "…".
    With ``limit``, the rest are named in a last "+N more" field, never dropped silently.
    ``cut=False`` keeps whole values: a cut text would let a hidden part be sent unseen
    (plan 1063-1157: the question shows the real action)."""
    items = [(str(k), v) for k, v in args.items() if k != classify.ACTION_ARG]
    rest = items[limit:] if limit is not None else []
    out: dict[str, str] = {}
    for key, value in items[:limit] if limit is not None else items:
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
        if _secret_arg(key) or config.looks_like_token(text):
            text = "***"
        text = redact(" ".join(text.split()))
        out[key] = _cut(text) if cut else text
    if rest:
        out[t("mcp.field.more", n=len(rest))] = ", ".join(k for k, _ in rest)
    return out


def _cut(text: str) -> str:
    return text if len(text) <= MAX_VALUE else text[: MAX_VALUE - 1] + "…"


def result_text(result: mcp_types.CallToolResult) -> str:
    parts: list[str] = []
    for block in result.content:
        kind = getattr(block, "type", "")
        if kind == "text":
            parts.append(str(getattr(block, "text", "")))
        elif kind == "resource":
            res = getattr(block, "resource", None)
            parts.append(str(getattr(res, "text", "") or f"[resource {getattr(res, 'uri', '')}]"))
        elif kind == "resource_link":
            parts.append(f"[link {getattr(block, 'uri', '')}]")
        else:
            parts.append(f"[{kind or 'content'} omitted]")
    if not any(p.strip() for p in parts) and result.structured_content is not None:
        parts = [json.dumps(result.structured_content, ensure_ascii=False, default=str)]
    return "\n".join(parts)


class McpManager:
    """Implements ``integrations.mcp.api.McpBackend``."""

    def __init__(
        self,
        paths: Paths,
        *,
        policy: Callable[[], PolicyEngine],
        bus: EventBus | None = None,
        redact: Callable[[str], str] | None = None,
        keyring_get: Callable[[str], str | None] = config.keyring_get,
        connection_factory: Callable[..., Connection] = Connection,
    ) -> None:
        self.paths = paths
        self._policy = policy
        self.bus = bus
        self._redact = redact or (lambda s: s)
        self._keyring_get = keyring_get
        self._factory = connection_factory
        self.approvals = classify.Approvals(paths.mcp_actions_file)
        self.entries: dict[str, dict[str, Any]] = {}
        self.connections: dict[str, Connection] = {}
        self._mtime: float | None = None
        self._closing: set[asyncio.Future[None]] = set()
        self._background: set[asyncio.Task[None]] = set()
        self.load_error: JarvisError | None = None
        self.reload()

    # ----------------------------------------------------------------- config

    def reload(self, *, force: bool = False) -> None:
        """Re-read mcp.json when it changed (hand edits count)."""
        try:
            mtime = self.paths.mcp_file.stat().st_mtime
        except FileNotFoundError:
            mtime = None
        if not force and mtime == self._mtime:
            return
        self._mtime = mtime
        try:
            entries = config.load_servers(self.paths.mcp_file)
            self.load_error = None
        except JarvisError as exc:
            self.load_error = exc
            entries = {}
        self.entries = entries
        for name in list(self.connections):
            conn = self.connections[name]
            entry = entries.get(name)
            if entry is None or not config.enabled(entry) or entry != conn.entry:
                del self.connections[name]
                if _loop_running():
                    task = asyncio.ensure_future(conn.close())
                    self._closing.add(task)
                    task.add_done_callback(self._closing.discard)
        for name, entry in entries.items():
            if config.enabled(entry) and name not in self.connections:
                conn = self._factory(name, entry, lookup=self._lookup, log_dir=self.paths.log_dir)
                self.connections[name] = conn
                if _loop_running():  # a server added by hand connects on its own
                    self._spawn(self._ensure_quiet(conn))

    async def _lookup(self, var: str) -> str | None:
        return await asyncio.to_thread(self._keyring_get, var)

    def enabled_names(self) -> list[str]:
        self.reload()
        return list(self.connections)

    async def connect_all(self) -> None:
        """Open every enabled server in parallel; failures stay in each server's status."""
        self.reload()
        await asyncio.gather(*(self._ensure_quiet(c) for c in list(self.connections.values())))

    def _spawn(self, coro: Any) -> None:
        task = asyncio.ensure_future(coro)
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    async def reconnect(self, *, all_: bool = False) -> None:
        """Try again the servers that are not up (R4: "tenta de novo sozinho"). ``all_``
        reopens every connection, as after a suspend (plan 2662)."""
        self.reload()
        conns = [c for c in self.connections.values() if all_ or not (c.up or c.connecting)]
        if all_:
            await asyncio.gather(*(c.close() for c in conns), return_exceptions=True)
        await asyncio.gather(*(self._ensure_quiet(c, force=True) for c in conns))

    async def watch(self, every: float = PAUSE_AFTER_DOWN) -> None:
        """Background loop: every minute, try the servers that are down again.
        shortcut: a fixed interval, no growing wait between rounds; evolve if a dead server's
        three tries every minute show up in the log as noise."""
        while True:
            await asyncio.sleep(every)
            await self.reconnect()

    async def _ensure_quiet(self, conn: Connection, *, force: bool = False) -> None:
        try:
            await conn.ensure(force=force)
            self._snapshot_if_new(conn)
        except JarvisError as exc:
            log.warning("mcp %s: %s", conn.name, exc.what)
        except Exception:
            log.exception("mcp %s: connect failed", conn.name)

    def _snapshot_if_new(self, conn: Connection) -> None:
        """A server turned on without approval (hand-written mcp.json): remember its tools
        with reading not approved, so later additions count as new (sensitive)."""
        if self.approvals.get(conn.name) is None:
            entries = {tl.name: classify.classify(tl) for tl in conn.tools}
            self.approvals.set(conn.name, classify.without_reads(entries))

    async def close(self) -> None:
        for task in list(self._background):
            task.cancel()
        await asyncio.gather(*self._background, return_exceptions=True)
        await asyncio.gather(*(c.close() for c in self.connections.values()), return_exceptions=True)

    # ----------------------------------------------------------------- McpBackend

    def servers(self) -> list[McpServerInfo]:
        self.reload()
        out: list[McpServerInfo] = []
        for name, conn in self.connections.items():
            err = conn.error
            out.append(
                McpServerInfo(
                    name,
                    conn.up,
                    len(conn.tools) if conn.up else 0,
                    f"{err.what} {err.fix}" if err is not None else "",
                )
            )
        return out

    async def list_tools(self, server: str) -> list[McpTool]:
        conn = self.connections.get(server) if server in self.enabled_names() else None
        if conn is None:
            return []
        try:
            await conn.ensure()
            self._snapshot_if_new(conn)
        except JarvisError as exc:
            log.warning("mcp %s: %s", server, exc.what)
            return []
        return [McpTool(tl.name, tl.description or "", dict(tl.input_schema or {})) for tl in conn.tools]

    async def call_tool(self, server: str, tool: str, args: dict[str, Any], ctx: RequestContext) -> ToolResult:
        try:
            return await self._call(server, tool, dict(args or {}), ctx)
        except JarvisError as exc:
            return from_error(exc)
        except Cancelled:
            return fail(t("mcp.err.cancelled"), t("mcp.err.cancelled.next"))
        except Exception as exc:
            log.exception("mcp %s.%s failed", server, tool)
            return fail(f"internal error: {type(exc).__name__}", "Tell the user; suggest jarvis doctor --report.")

    def rules_for(self, *, app: str | None, site: str | None, servers: list[str]) -> str:
        return rules.rules_for(self.paths, app=app, site=site, servers=servers)

    # ----------------------------------------------------------------- the call

    def _connection(self, server: str) -> Connection:
        self.reload()
        if server in self.connections:
            return self.connections[server]
        if server in self.entries:
            raise JarvisError(t("mcp.err.off.what", server=server), t("mcp.err.off.fix", server=server), code="mcp_off")
        raise JarvisError(t("mcp.err.unknown.what", server=server), t("mcp.err.unknown.fix"), code="mcp_unknown")

    def action_for(self, server: str, tool: str, args: Mapping[str, Any], live: Any, ctx: RequestContext) -> Action:
        stored_all = self.approvals.get(server)
        stored = stored_all.get(tool) if stored_all is not None else None
        category, action_value = classify.decide(stored, live, args)
        read = category == Category.READ
        fields = {t("mcp.field.server"): server, t("mcp.field.tool"): tool}
        if action_value is not None:
            shown_action = self._redact(action_value)
            fields[t("mcp.field.action")] = _cut(shown_action) if read else shown_action
        shown = summarize_args(args, self._redact, limit=MAX_FIELDS if read else None, cut=read)
        fields.update(shown)
        key = "mcp.action.summary_action" if action_value is not None else "mcp.action.summary"
        summary = t(key, server=server, tool=tool, action=action_value or "")
        if shown:  # the log line stays short; the question fields carry the whole values
            summary += " (" + ", ".join(f"{k}={_cut(v)}" for k, v in list(shown.items())[:2]) + ")"
        return Action(
            tool="mcp",
            category=category,
            summary=summary,
            fields=fields,
            external_text=ctx.external_text,
            proactive=ctx.proactive,
            details={"server": server, "mcp_tool": tool, "action": action_value or "", "args": shown},
        )

    async def _call(self, server: str, tool: str, args: dict[str, Any], ctx: RequestContext) -> ToolResult:
        conn = self._connection(server)
        await conn.ensure()
        self._snapshot_if_new(conn)
        live = conn.tool(tool)
        if live is None:
            return fail(t("mcp.err.no_tool.what", server=server, tool=tool), t("mcp.err.no_tool.fix"))
        # One yes to a whole list (end of meeting) covers this write: the token core set.
        action = runtime.stamp_approval(self.action_for(server, tool, args, live, ctx))
        policy = self._policy()
        verdict = await policy.authorize(action, ctx)
        if verdict.category is not None:
            action = replace(action, category=verdict.category)
        if not verdict.allowed:
            await policy.record(action, verdict, None, ctx)
            self._step(ctx, False, action.summary)
            return fail(verdict.reason or "not allowed", t("mcp.err.refused.next"))
        ctx.cancel.check()
        ok_ = recorded = False
        try:
            result = await self._race_cancel(conn.call(tool, args, repeat_safe=action.category == Category.READ), ctx)
            # Whatever came back was written by someone else (plan 2605-2606).
            ctx.external_text = True
            text = self._redact(result_text(result))
            ok_ = not result.is_error
            if result.is_error:
                outcome = Outcome(False, action.summary)
                tr = fail(" ".join(text.split())[:300] or "the tool failed", t("mcp.err.tool_error.next"))
            else:
                outcome = Outcome(True, action.summary)
                tr = ok(shorten(text, tool=f"mcp-{server}", outputs_dir=self.paths.outputs_dir) or "ok")
            recorded = True
            await policy.record(action, verdict, outcome, ctx)
            return tr
        except BaseException:
            if not recorded:
                await policy.record(action, verdict, Outcome(False, action.summary), ctx)
            raise
        finally:
            self._step(ctx, ok_, action.summary)

    async def _race_cancel(self, coro: Any, ctx: RequestContext) -> Any:
        task = asyncio.ensure_future(coro)
        cancel = asyncio.ensure_future(ctx.cancel.wait())
        try:
            done, _ = await asyncio.wait({task, cancel}, return_when=asyncio.FIRST_COMPLETED)
            if task in done:
                return task.result()
            task.cancel()
            raise Cancelled(ctx.cancel.reason)
        finally:
            cancel.cancel()

    def _step(self, ctx: RequestContext, ok_: bool, text: str) -> None:
        if self.bus is not None:
            self.bus.post(RequestStep(turn_id=ctx.turn_id, ok=ok_, text=text, tool="mcp"))


def _loop_running() -> bool:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True
