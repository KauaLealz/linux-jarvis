"""Core subsystem: the ACP brain, the turn runner, the ``ask`` command (K03, I2, C6).

* registers backend slot ``brain`` (core/api.py: ``oneshot``, ``submit``, ``quota``);
* registers the socket command ``ask`` (a free-text request). ``stop`` stays the daemon's
  fast built-in: it cancels ``ctx.current_request()``, whose cancel token sends
  ``session/cancel`` here;
* installs the request provider, so tools know which request they act for;
* follows ``ActiveWindowChanged`` and ``ModeChanged`` for the context block, and the
  capture's events for the ``listening to`` line (O7);
* holds a CLI request born while the screen is locked until it is unlocked (plan 1915-1916;
  voice holds its own, schedule its reminders); ``stop`` drops it;
* passes ``VoicePaused``/``VoiceResumed`` to the turn (its next tool call waits, V5);
* on ``Resumed`` (back from suspend) opens the conversation again if it needs it;
* on ``MemoryForgotten`` drops the conversations that saw the item (M1);
* over 95% of the plan, asks the quota again when it resets, so "available again" is said
  without waiting for the next request;
* never runs ``ReminderDue.do``: schedule submits every reminder itself;
* fills the ``claude`` status row and the ``requests`` counter.

Owner: core (K03).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from typing import Any, Literal

from linux_jarvis import brand, i18n
from linux_jarvis.audio.events import VoicePaused, VoiceResumed
from linux_jarvis.core import adapter
from linux_jarvis.core.api import ModelTier, OneshotKind, Quota, TurnResult
from linux_jarvis.core.brain import AcpBrain, BrainError, Sink
from linux_jarvis.core.bridge import MEMORY_TOOLS, McpBridge
from linux_jarvis.core.context import ActiveWindow
from linux_jarvis.core.events import (
    ActiveWindowChanged,
    CallEnded,
    CallStarted,
    Event,
    ModeChanged,
    QuotaUpdate,
    RequestStep,
    Resumed,
    Say,
    ScreenLocked,
    StopRequested,
)
from linux_jarvis.core.models import QUOTA_OFF, QUOTA_SLOW, alias_for, quota_level
from linux_jarvis.core.store import TurnStore
from linux_jarvis.core.strings import err
from linux_jarvis.core.turn import BusAskChannel, TurnRunner
from linux_jarvis.i18n import t
from linux_jarvis.memory.events import MemoryForgotten
from linux_jarvis.policy.types import NoAskChannel, Origin, RequestContext
from linux_jarvis.server import Reply, ReplyAskChannel, Request
from linux_jarvis.subsystem import DaemonContext, DoctorCheck, Level, StatusValue, Subsystem, SubsystemStatus
from linux_jarvis.tools.result import shorten

log = logging.getLogger(__name__)

QUOTA_RECHECK = 60.0  # seconds after resets_at (and between tries) to ask the quota again


class CoreBrain:
    """BrainBackend (core/api.py) on top of the ACP brain and the turn runner."""

    def __init__(self, brain: AcpBrain, runner: TurnRunner, ctx: DaemonContext) -> None:
        self.brain = brain
        self.runner = runner
        self.ctx = ctx

    async def oneshot(
        self,
        *,
        kind: OneshotKind,
        system: str,
        text: str,
        model: ModelTier = "quick",
        tools: Literal["none", "memory"] = "none",
    ) -> str:
        # shortcut: review/summary tool calls run as a headless request (origin schedule, nobody
        # to ask, so every question is a "no"); evolve when the contract carries an origin.
        # The input is always someone else's text (the screen, a transcript, past answers that
        # may quote pages or mails), so the external-text mark is on (plan 1894-1896).
        req = RequestContext(origin=Origin.SCHEDULE, ask=NoAskChannel(), external_text=True)
        claude = self.runner._claude_cfg()
        try:
            s = await self.brain.open_session(
                kind,
                system=system,
                model=alias_for(model, claude),
                jarvis_tools=MEMORY_TOOLS if tools == "memory" else None,
                user_servers=[],
                request=lambda: req,
                persist=False,
                title=f"{brand.NAME} {kind}",
            )
        except BrainError as exc:
            raise exc.error from exc
        parts: list[str] = []
        try:
            await self.brain.prompt(s, text, Sink(on_text=parts.append))
        except BrainError as exc:
            raise exc.error from exc
        finally:
            await self.brain.close_session(s)  # plan 1701: without it, 30 looks used over 4 GB
        return "".join(parts)

    async def submit(
        self,
        text: str,
        *,
        origin: Origin,
        accepted_offer: str | None = None,
        extra_context: str = "",
        language: str = "",
        approved: str | None = None,
        external_text: bool = False,
    ) -> TurnResult:
        """Raises JarvisError when the request fails (logged out, quota, Claude silent): every
        caller says or notifies ``what``/``fix``."""
        # callers may pass the plain value ("voice"); "" language: the user's locale
        req = RequestContext(origin=Origin(origin), language=language)
        # The question channel voice/setup registered for this origin (none: every question
        # is a "no").
        req.ask = BusAskChannel(self.ctx.ask_channel(req), self.ctx.bus, lambda: req)
        if accepted_offer is not None or external_text:
            # An offer comes from someone else's text (the screen the look read, a meeting's
            # transcript), and so does a reminder added while the mark was on: the mark is on
            # for the turn (plan 1894-1896, 1105-1109).
            req.external_text = True
        return await self.runner.run(text, req, accepted_offer=accepted_offer, extra=extra_context, approved=approved)

    def quota(self) -> Quota:
        return self.brain.quota


class CoreService(Subsystem):
    name = "core"

    def __init__(self) -> None:
        self.ctx: DaemonContext | None = None
        self.brain: AcpBrain | None = None
        self.runner: TurnRunner | None = None
        self.store: TurnStore | None = None
        self._unsubs: list[Any] = []
        self._warm: asyncio.Task[None] | None = None
        self._quota_level: str | None = None
        self._quota_check: asyncio.TimerHandle | None = None
        self._unlocked = asyncio.Event()
        self._unlocked.set()  # until watch says otherwise
        self._held: dict[int, RequestContext] = {}  # CLI requests waiting for the unlock (by id)
        self._listening: dict[str, bool] = {}  # app being captured -> in a call
        self._calls: set[str] = set()

    async def start(self, ctx: DaemonContext) -> None:
        from linux_jarvis.daemon import version

        self.ctx = ctx
        p = ctx.paths
        bridge = McpBridge(lambda: ctx.backends.mcp)
        self.brain = AcpBrain(
            bus=ctx.bus,
            bridge=bridge,
            command=lambda: adapter.adapter_command(p),
            env=lambda: adapter.adapter_env(p),
            cwd=adapter.work_dir(p),
            log_dir=p.log_dir,
            missing_hint=str(adapter.install_dir(p)),
            version=version(),
        )
        self.store = TurnStore(p.db_file)
        self.runner = TurnRunner(ctx, self.brain, self.store)
        self.runner.listening = self.listening_line
        bridge.approval = self.runner.approval_for
        bridge.step_allowed = self.runner.step_allowed
        ctx.set_request_provider(lambda: self.runner.current if self.runner else None)
        ctx.backends.register("brain", CoreBrain(self.brain, self.runner, ctx))
        ctx.commands.add("ask", self.on_ask)
        self._unsubs.append(
            ctx.bus.subscribe(
                (
                    ActiveWindowChanged,
                    ModeChanged,
                    StopRequested,
                    QuotaUpdate,
                    ScreenLocked,
                    VoicePaused,
                    VoiceResumed,
                    CallStarted,
                    CallEnded,
                    Resumed,
                    MemoryForgotten,
                ),
                self._on_event,
            )
        )
        self._unsubs.append(ctx.bus.subscribe(None, self._on_capture))
        # Open the conversation in the background: start() must return fast (plan B).
        self._warm = asyncio.ensure_future(self.runner.warm())

    async def stop(self) -> None:
        for unsub in self._unsubs:
            unsub()
        if self._warm is not None:
            self._warm.cancel()
        if self._quota_check is not None:
            self._quota_check.cancel()
        if self.runner is not None:
            self.runner.cancel_current("shutdown")
        if self.brain is not None:
            await self.brain.stop()
        if self.store is not None:
            self.store.close()

    def _on_event(self, ev: Event) -> None:
        assert self.runner is not None
        if isinstance(ev, ActiveWindowChanged):
            self.runner.window = ActiveWindow(ev.app, ev.title, ev.window_id, ev.site)
        elif isinstance(ev, ModeChanged):
            self.runner.mode_event = ev.mode
        elif isinstance(ev, StopRequested):
            self.runner.cancel_current("stop")  # voice, hotkey, tray: same as jarvis stop
            for req in list(self._held.values()):
                req.cancel.cancel("stop")
        elif isinstance(ev, QuotaUpdate):
            self._on_quota(ev)
        elif isinstance(ev, ScreenLocked):
            if ev.locked:
                self._unlocked.clear()
            else:
                self._unlocked.set()
        elif isinstance(ev, VoicePaused):
            self.runner.pause(ev.turn_id)
        elif isinstance(ev, VoiceResumed):
            self.runner.resume(ev.turn_id)
        elif isinstance(ev, CallStarted):
            self._calls.add(ev.app)
        elif isinstance(ev, CallEnded):
            self._calls.discard(ev.app)
        elif isinstance(ev, Resumed):
            # Back from suspend (plan 2662): reconnect a dead adapter and, after 30 min
            # asleep, start the conversation again, before the first request needs it.
            self._warm = asyncio.ensure_future(self.runner.warm())
        elif isinstance(ev, MemoryForgotten):
            self.runner.forgotten()

    def _on_capture(self, ev: Event) -> None:
        """Which app a capture listens to (O7).

        shortcut: capture's own events live in ``audio.capture.engine``, which core may not
        import (acting module), so they are told apart by class name; the line shows from the
        first transcribed line on. Evolve to a shared ``ListenChanged`` event
        (docs/dev/requests/core.md, item 17)."""
        kind = type(ev).__name__
        if kind == "CaptureLineAdded":
            self._listening[str(getattr(ev, "app", ""))] = True
        elif kind == "CaptureEnded":
            self._listening.pop(str(getattr(ev, "app", "")), None)

    def listening_line(self) -> str:
        """ "Firefox (a meeting)" while a capture runs, "" otherwise."""
        names = [
            ActiveWindow(app, "").display_app + (" (a meeting)" if app in self._calls else "")
            for app in self._listening
            if app
        ]
        return ", ".join(names)

    async def _until_unlocked(self, req: RequestContext, reply: Reply) -> bool:
        """Hold a request born while the screen is locked. False when it was cancelled."""
        if self._unlocked.is_set():
            return True
        await reply.say(t("core.waiting_unlock"))
        self._held[id(req)] = req
        unlocked = asyncio.ensure_future(self._unlocked.wait())
        cancelled = asyncio.ensure_future(req.cancel.wait())
        try:
            await asyncio.wait({unlocked, cancelled}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            self._held.pop(id(req), None)
            unlocked.cancel()
            cancelled.cancel()
        return not req.cancel.cancelled

    def _on_quota(self, ev: QuotaUpdate) -> None:
        """Over 95% the look turns off (watch reads QuotaUpdate); say when and when it is back."""
        level = quota_level(Quota(ev.used_percent, None))
        prev, self._quota_level = self._quota_level, level
        self._recheck_quota(level, ev.resets_at)
        if prev is None or prev == level:
            return
        when = time.strftime("%H:%M", time.localtime(ev.resets_at)) if ev.resets_at else "?"
        if level == "off":
            text = t("core.quota_low", percent=f"{ev.used_percent:.0f}", time=when)
        elif prev == "off":
            text = t("core.quota_back")
        else:
            return
        assert self.ctx is not None
        self.ctx.bus.post(Say(turn_id=None, text=text, language=i18n.language()))

    def _recheck_quota(self, level: str, resets_at: float | None) -> None:
        """While the plan is over 95%, ask the adapter again once ``resets_at`` passed: no
        update arrives by itself until the next request. A stale answer (still over, reset
        time past) arms the next try ``QUOTA_RECHECK`` seconds later.

        shortcut: the timer runs on the monotonic clock, so after a suspend it fires late;
        evolve to checking on ``Resumed`` too if that shows up."""
        if self._quota_check is not None:
            self._quota_check.cancel()
            self._quota_check = None
        if level != "off" or resets_at is None or self.brain is None or self.ctx is None:
            return
        brain = self.brain

        def ask() -> None:
            task = asyncio.ensure_future(brain.refresh_quota())
            task.add_done_callback(lambda f: f.cancelled() or f.exception())

        delay = max(resets_at - time.time(), 0.0) + QUOTA_RECHECK
        self._quota_check = self.ctx.bus.loop.call_later(delay, ask)

    # ----------------------------------------------------------------- ask

    async def on_ask(self, request: Request, reply: Reply) -> dict[str, Any] | None:
        assert self.ctx is not None and self.runner is not None
        ctx = self.ctx
        text = str(request.arg("text") or "")
        stdin = request.arg("stdin") or ""
        req = RequestContext(origin=Origin.CLI, peer=request.peer, tty=request.tty, language=i18n.language())
        # A terminal Jarvis itself runs could answer its own questions: every one is a "no".
        inner = NoAskChannel() if request.peer.from_jarvis else ReplyAskChannel(reply)
        req.ask = BusAskChannel(inner, ctx.bus, lambda: req)
        extra = ""
        if isinstance(stdin, str) and stdin.strip():
            extra = shorten(stdin, tool="input", outputs_dir=ctx.paths.outputs_dir)
            req.external_text = True  # piped text may be anyone's (a page, a mail, a log)

        queue: asyncio.Queue[Event | None] = asyncio.Queue()

        def mine(ev: Event) -> None:
            if req.turn_id is not None and getattr(ev, "turn_id", None) == req.turn_id:
                queue.put_nowait(ev)

        async def forward() -> None:
            while (ev := await queue.get()) is not None:
                if isinstance(ev, Say):
                    await reply.say(ev.text, ev.show)
                elif isinstance(ev, RequestStep):
                    await reply.step(ev.ok, ev.text)

        unsub = ctx.bus.subscribe((Say, RequestStep), mine)
        forwarder = asyncio.ensure_future(forward())
        on_ctrl_c = asyncio.ensure_future(reply.cancelled.wait())
        on_ctrl_c.add_done_callback(lambda f: f.cancelled() or req.cancel.cancel("ctrl+c"))
        try:
            if await self._until_unlocked(req, reply):
                result = await self.runner.run(text, req, extra=extra)
            else:
                result = TurnResult(None, "cancelled")
        finally:
            on_ctrl_c.cancel()
            for _ in range(3):  # let the bus deliver the turn's last events
                await asyncio.sleep(0)
            unsub()
            queue.put_nowait(None)
            with contextlib.suppress(Exception):
                await asyncio.wait_for(forwarder, 2)
        if result.state == "cancelled":
            # The server answers done(state="cancelled") for a None result once the reply is
            # marked cancelled; raising CancelledError would drop the done line. A stop from
            # elsewhere (jarvis stop, voice) marks it here.
            reply.cancelled.set()
            return None
        timings = self.runner.last_timings.get(result.turn_id or -1, {})
        return {"turn_id": result.turn_id, "state": result.state, "model": timings.get("model"), "timings": timings}

    # ----------------------------------------------------------------- status

    def _percent(self, q: Quota) -> str:
        return f"{q.used_percent:.0f}%" if q.used_percent is not None else t("core.unknown_percent")

    def status(self) -> SubsystemStatus:
        b, r = self.brain, self.runner
        if b is None or r is None:
            return SubsystemStatus(Level.WARN, rows={"claude": StatusValue(t("core.status.starting"), Level.WARN)})
        model = (b.model_shown or alias_for("default", r._claude_cfg())).capitalize()
        pct = self._percent(b.quota)
        if b.state == "missing":
            value = StatusValue(t("core.err.adapter_missing.what"), Level.ERROR)
        elif b.state == "logged_out":
            value = StatusValue(t("core.status.logged_out"), Level.ERROR)
        elif b.state == "offline":
            value = StatusValue(t("core.status.offline", detail=b.detail or "?"), Level.ERROR)
        elif b.state == "starting":
            value = StatusValue(t("core.status.starting"), Level.WARN)
        elif b.account_kind and b.account_kind != "account":
            value = StatusValue(t("core.status.api_key", model=model), Level.WARN)
        else:
            key = "core.status.busy" if r.current is not None else "core.status.ready"
            used = b.quota.used_percent or 0.0
            level = Level.ERROR if used > QUOTA_OFF else Level.WARN if used >= QUOTA_SLOW else Level.OK
            value = StatusValue(t(key, model=model, percent=pct), level)
        today = 0
        if self.store is not None:
            midnight = time.mktime((*time.localtime()[:3], 0, 0, 0, 0, 0, -1))
            with contextlib.suppress(Exception):
                today = self.store.count_since(midnight)
        level = value.level
        return SubsystemStatus(
            level=level,
            summary=value.text if level != Level.OK else "",
            rows={"claude": value},
            today={"requests": today},
        )

    async def doctor_check(self) -> list[DoctorCheck]:
        assert self.ctx is not None
        p = self.ctx.paths
        checks: list[DoctorCheck] = []
        cmd = adapter.adapter_command(p)
        checks.append(
            DoctorCheck(
                t("core.doctor.adapter"),
                cmd is not None,
                " ".join(cmd) if cmd else t("core.doctor.adapter.missing"),
                "" if cmd else err("adapter_missing", path=adapter.install_dir(p)).fix,
            )
        )
        exe = adapter.claude_executable()
        checks.append(
            DoctorCheck(
                t("core.doctor.claude"),
                exe is not None,
                exe or t("core.doctor.claude.missing"),
                "" if exe else t("core.doctor.claude.fix"),
            )
        )
        if self.brain is not None:
            logged_in = self.brain.state not in ("logged_out", "missing")
            detail = self.brain.account_kind or self.brain.state
            checks.append(
                DoctorCheck(
                    t("core.doctor.login"), logged_in, detail, "" if logged_in else t("core.err.logged_out.fix")
                )
            )
        return checks


def create() -> Subsystem:
    return CoreService()
