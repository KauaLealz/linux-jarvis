"""One request from start to end (plan 1587-1667).

* One request at a time: a new one waits for the current one (the look runs in its own
  session and never waits).
* The context block goes first (context.py); the answer streams back as one ``Say`` per
  sentence, ``<show>`` blocks as their own events, a ``RequestStep`` per tool.
* Cancel (plan 1659-1666): ``session/cancel`` to Claude, the request's cancel token reaches
  the running tools, and the turn is recorded as cancelled. What was done stays logged.
* Model: default; opus when asked or after two failures in the same task; haiku for simple
  requests at 80% of the plan (models.py). The haiku requests go to their own quick
  conversation, so the main one never flips model request by request (a new model rereads
  the whole conversation, plan 1687-1689).
* Rules: ``rules.md`` sits in the session's instructions. When it changes, the conversation
  starts again with the new rules and a summary of the last turns.
* Failures (plan 2621-2635): 10 s without an answer -> warn and try once more; the adapter
  died -> it reconnects and the conversation resumes with a summary; logged out -> an error
  whose fix is ``claude auth login``.
* Each turn is a row of ``turns`` (origin, request, answer, model, trips, state, stage
  timings); the timings also go to the technical log.
* Claude's own web reads (WebFetch, WebSearch) are logged as read actions decided by
  ``claude-builtin``: ``jarvis log`` shows them like every other action (P6, I4).
* ``approved`` (a token from ``policy.approve_list``) reaches the turn's tool calls out of
  band (``tools.runtime.approving``); it never goes into prompt text.
* Exact repeat (plan 168, 1635; M3): when the request repeats a recipe's ``says`` words,
  the recipe runs through ``tools.call("recipe", ...)`` before the first prompt (each step
  through policy; a list that needs a yes is asked once at the start, plan 1109-1110), and
  the prompt says what it did: one trip instead of a call and an answer. When it fails,
  the recipe tool counts the failure (two in a row retire it) and Claude does the task.
* Voice pause (V5): while voice talks over a turn (``VoicePaused``), its next tool call waits
  for ``VoiceResumed`` or a stop.
* Forget (M1): after ``MemoryForgotten`` the conversations that saw the item are closed
  before the next prompt and a new one opens without a recap of earlier turns. They are
  opened with ``persistSession: false``: nothing loads a saved conversation, so Claude Code
  keeps no transcript of it.

Owner: core (K03).
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import itertools
import json
import logging
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from linux_jarvis import brand, i18n, prompts, tools
from linux_jarvis.core import context
from linux_jarvis.core.api import TurnResult
from linux_jarvis.core.brain import BUILTIN_TOOLS, AcpBrain, BrainError, Session, Sink, ToolEvent, idle_clock
from linux_jarvis.core.events import (
    AskAnswered,
    AskStarted,
    EventBus,
    RequestDone,
    RequestStarted,
    RequestStep,
    Say,
)
from linux_jarvis.core.models import ModelChooser, alias_for, points_at_screen
from linux_jarvis.core.store import TurnStore
from linux_jarvis.core.stream import Piece, SpeechSplitter
from linux_jarvis.core.strings import err
from linux_jarvis.errors import JarvisError
from linux_jarvis.i18n import t
from linux_jarvis.memory import recipes
from linux_jarvis.policy.types import (
    Action,
    Answer,
    AskChannel,
    Category,
    Decision,
    Outcome,
    Question,
    RequestContext,
    Verdict,
)
from linux_jarvis.tools import runtime

if TYPE_CHECKING:
    from linux_jarvis.subsystem import DaemonContext

log = logging.getLogger(__name__)
timing_log = logging.getLogger("linux_jarvis.core.timings")

CONVERSATION_IDLE = 30 * 60.0  # the conversation restarts after 30 min without use (plan 1678)
RESUME_WINDOW = 30 * 60.0  # turns summarized after a reconnect
RESUME_TURNS = 5
STOP_REASONS_FAILED = {"refusal", "max_tokens", "max_turn_requests"}
WEB_KINDS = {"fetch", "search"}

_ask_ids = itertools.count(1)


def _noop() -> None:
    return None


class BusAskChannel(AskChannel):
    """The request's question channel, plus ``AskStarted``/``AskAnswered`` on the bus (act and
    keys freeze while a question is open, plan 1917; ``log -f`` shows it). For CLI requests the
    inner channel is ``server.ReplyAskChannel``: the question appears in the terminal that asked."""

    def __init__(self, inner: AskChannel, bus: EventBus, req: Callable[[], RequestContext | None]) -> None:
        self.inner = inner
        self.bus = bus
        self._req = req

    async def ask(self, question: Question) -> Answer:
        ask_id = next(_ask_ids)
        req = self._req()
        self.bus.post(
            AskStarted(
                ask_id=ask_id,
                turn_id=req.turn_id if req else None,
                title=question.title,
                fields=dict(question.fields),
                timeout=question.timeout,
            )
        )
        answer = await self.inner.ask(question)
        self.bus.post(AskAnswered(ask_id=ask_id, value=answer.value, timed_out=answer.timed_out))
        return answer


class _TurnState:
    """Live bookkeeping of one prompt: speech, steps, trips, first-sentence time."""

    def __init__(self, runner: TurnRunner, req: RequestContext, t0: float) -> None:
        self.runner = runner
        self.req = req
        self.t0 = t0
        self.splitter = SpeechSplitter()
        self.first_text: float | None = None
        self.first_say: float | None = None
        self.prompt_started = 0.0
        self.trips = 0
        self.running: set[str] = set()
        self.seen_tools = False
        self.servers: tuple[str, ...] = ()
        self.records: list[asyncio.Future[None]] = []

    async def _record_web(self, title: str, done: bool) -> None:
        """Claude's own web reads go to the action log like every other action (P6, I4)."""
        action = Action(
            tool="web", category=Category.READ, summary=title, external_text=True, proactive=self.req.proactive
        )
        verdict = Verdict(True, Decision.AUTO, "claude-builtin", category=Category.READ)
        await self.runner.ctx.policy.record(action, verdict, Outcome(done, title), self.req)

    async def recorded(self) -> None:
        """Wait for the web reads still being written to the log."""
        for res in await asyncio.gather(*self.records, return_exceptions=True):
            if isinstance(res, BaseException):
                log.error("recording a web read failed: %r", res)

    @property
    def produced(self) -> bool:
        return self.splitter.produced or self.seen_tools

    def start_prompt(self) -> None:
        self.prompt_started = time.monotonic()
        self.trips += 1

    def on_text(self, chunk: str) -> None:
        if self.first_text is None:
            self.first_text = time.monotonic() - self.prompt_started
        self.emit(self.splitter.feed(chunk))

    def emit(self, pieces: list[Piece]) -> None:
        for p in pieces:
            if p.text and self.first_say is None:
                self.first_say = time.monotonic() - self.t0
            self.runner.bus.post(Say(turn_id=self.req.turn_id, text=p.text, show=p.show, language=self.req.language))

    def on_tool(self, ev: ToolEvent) -> None:
        self.seen_tools = True
        if ev.status in ("completed", "failed"):
            # Tool name only (never arguments or URLs): the technical log holds no content.
            log.info("tool %s %s", ev.title.split(" ", 1)[0][:60], ev.status)
            if ev.id in self.running:
                self.running.discard(ev.id)
                if not self.running:
                    self.trips += 1  # the results go back to Claude: one more trip
            title = ev.title
            # Jarvis tools and the user's MCP servers emit their own steps through policy.
            # The adapter titles them "mcp__jarvis__recall" or "jarvis: recall".
            ours = title.startswith(("mcp__", "ToolSearch")) or any(
                title.startswith(f"{name}: ") for name in self.servers
            )
            if title and not ours:
                done = ev.status == "completed"
                self.runner.bus.post(RequestStep(turn_id=self.req.turn_id, ok=done, text=title, tool="web"))
                self.records.append(asyncio.ensure_future(self._record_web(title, done)))
        else:
            if ev.id not in self.running:
                self.running.add(ev.id)
            if ev.kind in WEB_KINDS or ev.title.startswith(("WebFetch", "WebSearch", "Fetch", "Web search")):
                self.req.external_text = True  # pages are someone else's text


class TurnRunner:
    def __init__(self, ctx: DaemonContext, brain: AcpBrain, store: TurnStore) -> None:
        self.ctx = ctx
        self.bus = ctx.bus
        self.brain = brain
        self.store = store
        self.current: RequestContext | None = None
        self.conversation: Session | None = None
        self.quick: Session | None = None  # haiku conversation for simple requests at >= 80%
        self.chooser = ModelChooser()
        self.window: context.ActiveWindow | None = None
        self.mode_event: str | None = None
        self.resume_pending = False
        self.last_timings: dict[int, dict[str, Any]] = {}
        self.last_model = ""
        self.approval: str | None = None  # the current turn's list token (never in prompt text)
        self.listening: Callable[[], str] = lambda: ""
        self._paused: int | None = None  # turn id voice paused (V5)
        self._forgotten = False  # a memory item was forgotten: drop the conversations (M1)
        self._resumed = asyncio.Event()
        self._resumed.set()
        self._lock = asyncio.Lock()
        self._conv_lock = asyncio.Lock()
        brain.on_reconnect = self._after_reconnect

    # ----------------------------------------------------------------- conversation

    def _claude_cfg(self) -> dict[str, Any]:
        try:
            return self.ctx.config.section("claude")
        except KeyError:
            return {}

    def _user_servers(self) -> list[str]:
        try:
            return [s.name for s in self.ctx.backends.mcp.servers() if s.up]
        except Exception:
            log.exception("mcp servers() failed")
            return []

    def _global_rules(self) -> str:
        try:
            return self.ctx.backends.mcp.rules_for(app=None, site=None, servers=[]).strip()
        except Exception:
            log.exception("rules_for failed")
            return ""

    def system_prompt(self, rules: str | None = None) -> str:
        from linux_jarvis.core.adapter import user_name

        base = prompts.load("base", user_name=user_name())
        rules = self._global_rules() if rules is None else rules
        return f"{base.rstrip()}\n\n{rules}\n" if rules else base

    def _after_reconnect(self) -> None:
        self.resume_pending = True
        self.bus.post(RequestStep(turn_id=None, ok=True, text=t("core.reconnected"), tool="claude"))
        task = asyncio.ensure_future(self.warm())
        task.add_done_callback(lambda f: f.cancelled() or f.exception())

    def forgotten(self) -> None:
        """A memory item was forgotten (M1): the live conversations still hold it in their
        history. They close before the next prompt (never under a running turn, which may be
        the one that called forget), and nothing of the earlier turns is recapped."""
        self._forgotten = True
        if self.current is None:
            task = asyncio.ensure_future(self.warm())
            task.add_done_callback(lambda f: f.cancelled() or f.exception())

    async def warm(self) -> None:
        """Open the conversation now (plan: open since login), so the first request is fast."""
        with contextlib.suppress(BrainError):
            await self._conversation()

    async def _conversation(self, quick: bool = False) -> Session:
        """The conversation (or, with ``quick``, the haiku one), opened or reopened as needed."""
        async with self._conv_lock:
            if self._forgotten:
                self._forgotten, self.resume_pending = False, False
                for old in (self.conversation, self.quick):
                    if old is not None:
                        await self.brain.close_session(old)
                self.conversation = self.quick = None
            s = self.quick if quick else self.conversation
            rules = self._global_rules()
            servers = self._user_servers()
            carry_mark = False  # a resumed conversation keeps the external-text mark
            if s is not None and self.brain.alive(s) and idle_clock() - s.last_used > CONVERSATION_IDLE:
                await self.brain.close_session(s)
                s = None  # a new conversation: the external-text mark resets
            elif s is not None and self.brain.alive(s) and s.rules != rules:
                log.info("rules.md changed; the conversation starts again with the new rules")
                await self.brain.close_session(s)
                carry_mark, s = s.external_text, None
                self.resume_pending = self.resume_pending or not quick
            elif s is not None and self.brain.alive(s) and not set(servers) <= set(s.server_names):
                # The conversation opens at start, often before the user's MCP servers
                # answer: without this, Claude never saw a server that came up later.
                log.info("an MCP server came up; the conversation starts again with it")
                await self.brain.close_session(s)
                carry_mark, s = s.external_text, None
                self.resume_pending = self.resume_pending or not quick
            elif s is not None and not self.brain.alive(s):
                carry_mark, s = s.external_text, None
                self.resume_pending = self.resume_pending or not quick
            if s is None:
                if quick:
                    self.quick = None
                else:
                    self.conversation = None
                tier = "quick" if quick else "default"
                s = await self.brain.open_session(
                    "conversation",
                    system=self.system_prompt(rules),
                    model=alias_for(tier, self._claude_cfg()),
                    jarvis_tools="all",
                    user_servers=servers,
                    request=lambda: self.current,
                    persist=False,
                    title=f"{brand.NAME} {'quick conversation' if quick else 'conversation'}",
                    builtin_tools=BUILTIN_TOOLS,
                )
                s.external_text, s.rules = carry_mark, rules
                if quick:
                    self.quick = s
                else:
                    self.conversation = s
            return s

    def _earlier(self) -> str:
        if not self.resume_pending:
            return ""
        self.resume_pending = False
        try:
            turns = self.store.recent(since=time.time() - RESUME_WINDOW, limit=RESUME_TURNS)
        except Exception:
            return ""
        lines = [f"- user: {' '.join(q.split())[:200]} | you: {' '.join(a.split())[:200]}" for q, a in turns]
        return "\n".join(lines)

    # ----------------------------------------------------------------- context sources

    def _sources(self) -> context.Sources:
        b = self.ctx.backends

        async def memory(request: str, app: str | None) -> str:
            return await b.memory.context_block(request, app=app)

        def rules(app: str | None, site: str | None) -> str:
            text = b.mcp.rules_for(app=app, site=site, servers=self._user_servers()).strip()
            glob = self._global_rules()
            if glob and text.startswith(glob):  # rules.md already sits in the instructions
                text = text[len(glob) :].strip()
            return text

        async def read_window(req: RequestContext) -> str | None:
            with runtime.using_request(req):
                res = await tools.call("look", {})
            return res.text if res.ok else None

        return context.Sources(
            memory=memory,
            rules=rules,
            read_window=read_window,
            policy=lambda: self.ctx.policy,
            window=lambda: self.window,
            mode_event=lambda: self.mode_event,
            listening=self.listening,
        )

    # ----------------------------------------------------------------- the turn

    def approval_for(self, req: RequestContext) -> str | None:
        """The list token of ``req``'s turn (tool calls of other sessions get none)."""
        return self.approval if req is self.current else None

    def pause(self, turn_id: int | None) -> None:
        """Voice talks over the turn: its next tool call waits (V5)."""
        if turn_id is not None and self.current is not None and self.current.turn_id == turn_id:
            self._paused = turn_id
            self._resumed.clear()

    def resume(self, turn_id: int | None) -> None:
        if turn_id is None or turn_id == self._paused:
            self._paused = None
            self._resumed.set()

    async def step_allowed(self, req: RequestContext) -> bool:
        """Wait while voice holds ``req``'s turn. False when it was cancelled meanwhile."""
        if req is self.current and not self._resumed.is_set():
            resumed = asyncio.ensure_future(self._resumed.wait())
            cancelled = asyncio.ensure_future(req.cancel.wait())
            try:
                await asyncio.wait({resumed, cancelled}, return_when=asyncio.FIRST_COMPLETED)
            finally:
                resumed.cancel()
                cancelled.cancel()
        return not req.cancel.cancelled

    def cancel_current(self, reason: str = "stop") -> bool:
        req = self.current
        if req is None:
            return False
        req.cancel.cancel(reason)
        return True

    async def _acquire(self, req: RequestContext) -> bool:
        """Wait for the running request to end. False if cancelled while waiting."""
        if not self._lock.locked():
            await self._lock.acquire()
            return True
        get = asyncio.ensure_future(self._lock.acquire())
        cancelled = asyncio.ensure_future(req.cancel.wait())
        try:
            await asyncio.wait({get, cancelled}, return_when=asyncio.FIRST_COMPLETED)
        except BaseException:
            self._give_back(get)
            raise
        finally:
            cancelled.cancel()
        if get.done() and not get.cancelled() and not req.cancel.cancelled:
            return True
        self._give_back(get)
        return False

    def _give_back(self, get: asyncio.Future[Any]) -> None:
        """Abandon a pending acquire without leaking the lock."""
        if get.done():
            if not get.cancelled():
                self._lock.release()
            return
        get.cancel()
        get.add_done_callback(lambda f: f.cancelled() or self._lock.release())

    async def run(
        self,
        text: str,
        req: RequestContext,
        *,
        accepted_offer: str | None = None,
        extra: str = "",
        approved: str | None = None,
    ) -> TurnResult:
        """Run one request. Raises JarvisError when it fails (after recording it).
        ``approved``: a ``policy.approve_list`` token for the turn's tool calls."""
        t0 = time.monotonic()
        if not text.strip():
            raise err("empty")
        if not req.language:
            req.language = i18n.language()
        if not await self._acquire(req):
            return TurnResult(None, "cancelled")
        timings: dict[str, Any] = {"wait": round(time.monotonic() - t0, 3)}
        turn_id: int | None = None
        try:
            turn_id = self.store.start(req.origin.value, text)
            req.turn_id = turn_id
            self.current, self.approval = req, approved
            self.bus.post(RequestStarted(turn_id=turn_id, origin=req.origin.value, text=text))
            return await self._turn(text, req, t0, timings, accepted_offer=accepted_offer, extra=extra)
        finally:
            self.current, self.approval = None, None
            self.resume(None)
            self._lock.release()
            if turn_id is not None:
                timings["total"] = round(time.monotonic() - t0, 3)
                self.last_timings[turn_id] = timings
                while len(self.last_timings) > 20:
                    self.last_timings.pop(next(iter(self.last_timings)))
                timing_log.info(json.dumps({"turn": turn_id, **timings}))
                with contextlib.suppress(Exception):
                    self.store.set_timings(turn_id, timings)

    async def _turn(
        self,
        text: str,
        req: RequestContext,
        t0: float,
        timings: dict[str, Any],
        *,
        accepted_offer: str | None,
        extra: str,
    ) -> TurnResult:
        assert req.turn_id is not None
        live = _TurnState(self, req, t0)
        model = ""
        quick = False
        remove_cancel: Callable[[], None] = _noop
        state = "failed"
        error: JarvisError | None = None
        try:
            choice = self.chooser.choose(text, self.brain.quota)
            quick = choice.tier == "quick"
            model = alias_for(choice.tier, self._claude_cfg())
            session = await self._conversation(quick=quick)
            live.servers = session.server_names
            req.external_text = req.external_text or session.external_text
            remove_cancel = req.cancel.on_cancel(functools.partial(self.brain.cancel, session))
            tr = time.monotonic()
            recipe_note = await self._repeat(text, req)
            timings["recipe"] = round(time.monotonic() - tr, 3)
            tc = time.monotonic()
            parts = await context.gather(
                self._sources(),
                req,
                text,
                language=req.language,
                wants_screen=points_at_screen(text),
                accepted_offer=accepted_offer,
                recipe=recipe_note,
                extra=extra,
                earlier="" if quick else self._earlier(),
            )
            timings["context"] = round(time.monotonic() - tc, 3)
            timings["sources"] = parts.timings
            prompt_text = context.render(parts, text)
            if session.model != model:
                tm = time.monotonic()
                await self.brain.set_model(session, model)
                timings["model_switch"] = round(time.monotonic() - tm, 3)
            timings["model"], timings["model_reason"] = model, choice.reason
            self.last_model = model
            stop = await self._prompt_with_retry(session, prompt_text, live, req, quick=quick)
            live.emit(live.splitter.flush())
            if req.cancel.cancelled or stop == "cancelled":
                state = "cancelled"
            elif stop in STOP_REASONS_FAILED:
                state, error = "failed", err("refused", reason=stop)
            else:
                state = "done"
        except BrainError as exc:
            live.emit(live.splitter.flush())
            state, error = ("cancelled", None) if req.cancel.cancelled else ("failed", exc.error)
        except asyncio.CancelledError:
            state = "cancelled"
            raise
        finally:
            remove_cancel()
            current = self.quick if quick else self.conversation  # a retry may have reopened it
            if current is not None:
                current.external_text = current.external_text or req.external_text
            timings["first_text"] = round(live.first_text, 3) if live.first_text is not None else None
            timings["first_say"] = round(live.first_say, 3) if live.first_say is not None else None
            timings["trips"] = live.trips
            answer = live.splitter.answer
            with contextlib.suppress(Exception):
                self.store.finish(req.turn_id, answer=answer, model=model, trips=live.trips, state=state)
            if state != "cancelled":
                self.chooser.finished(failed=state == "failed")
            self.bus.post(RequestDone(turn_id=req.turn_id, state=state, answer=answer, trips=live.trips))  # type: ignore[arg-type]
        await live.recorded()
        if error is not None:
            raise error
        try:
            outcomes = self.store.outcomes(req.turn_id)
        except Exception:
            log.exception("reading the turn's steps failed")
            outcomes = []
        return TurnResult(req.turn_id, state, live.splitter.answer, list(live.splitter.shown), outcomes)  # type: ignore[arg-type]

    async def _repeat(self, text: str, req: RequestContext) -> str:
        """Run the recipe whose ``says`` words ``text`` repeats; the ``recipe:`` context line
        ("" when no recipe matches). Proactive requests never run one."""
        if req.proactive:
            return ""
        try:
            found = recipes.exact(text, await self.ctx.backends.recipes.list())
        except Exception as exc:  # recipes not running, a full disk: Claude does the task
            log.debug("recipe lookup skipped: %s", type(exc).__name__)
            return ""
        if found is None:
            return ""
        recipe, values = found
        args: dict[str, Any] = {"action": "run", "name": recipe.name}
        if values:
            args["params"] = values
        with runtime.using_request(req), runtime.approving(self.approval):
            result = await tools.call("recipe", args)
        if result.ok:
            done = "; ".join(line for line in result.text.splitlines() if line.strip())
            return f"{recipe.name} already ran for this request ({done}). Do not redo it; tell the user the result."
        if result.next == runtime.NEXT_REFUSED:
            return f"{recipe.name} did not run: {result.reason.rstrip('.')}. Tell the user and stop."
        return f"{recipe.name} failed: {result.reason.rstrip('.')}. Do the task step by step."

    async def _prompt_with_retry(
        self, session: Session, text: str, live: _TurnState, req: RequestContext, *, quick: bool = False
    ) -> str:
        sink = Sink(on_text=live.on_text, on_tool=live.on_tool)
        for attempt in (1, 2):
            if req.cancel.cancelled:
                return "cancelled"
            live.start_prompt()
            try:
                return await self.brain.prompt(session, text, sink)
            except BrainError as exc:
                if req.cancel.cancelled:
                    return "cancelled"
                # A tool that already ran (even one whose update never reached us) must not
                # run twice: no retry then.
                ran = live.produced or session.tool_calls > 0
                if attempt == 2 or ran or exc.kind not in ("silent", "died", "acp"):
                    raise
                log.warning("claude %s; trying again", exc.kind)
                self.bus.post(Say(turn_id=req.turn_id, text=t("core.retrying"), language=req.language))
                if exc.kind == "died":
                    # A new session knows nothing: resume with a summary of the last turns.
                    session = await self._conversation(quick=quick)
                    earlier = "" if quick else self._earlier()
                    if earlier:
                        text = f"earlier in this conversation:\n{earlier}\n{text}"
                    req.cancel.on_cancel(functools.partial(self.brain.cancel, session))
        raise AssertionError("unreachable")
