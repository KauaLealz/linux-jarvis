"""The capture subsystem: wires the engine (audio thread) to the daemon (core loop).

Core-loop side: the ``capture`` backend for the ``listen`` tool, the ``listen`` socket
command, the call offer (O1), the Meet reader (O4, mute), "did it end?" (O3), and the end
of a meeting (O5, O6). Every start goes through ``tools.call("listen")`` so policy
decides it (sensitive: always asks; blocked apps are refused without asking).
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import logging
import shutil
import time
from collections.abc import Callable, Coroutine, Sequence
from typing import Any, TypeVar

from linux_jarvis import errors, protocol, tools
from linux_jarvis.audio.api import ListenState, Transcriber
from linux_jarvis.audio.capture import texts
from linux_jarvis.audio.capture.engine import (
    CaptureEnded,
    CaptureLineAdded,
    CaptureProblem,
    CaptureSilent,
    Engine,
    stt_missing,
)
from linux_jarvis.audio.capture.meet import MeetReader, is_browser
from linux_jarvis.audio.capture.notify import NotificationAsk
from linux_jarvis.audio.capture.pulse import PulseWatcher
from linux_jarvis.audio.capture.store import CaptureStore
from linux_jarvis.audio.capture.summary import (
    ACCEPTED,
    render,
    save_request,
    summarize,
    summary_timeout,
    task_line,
)
from linux_jarvis.core.api import ToolOutcome
from linux_jarvis.core.events import CallEnded, CallStarted, ListenRequested, Say
from linux_jarvis.desktop.api import WindowInfo
from linux_jarvis.i18n import t
from linux_jarvis.policy.types import (
    Action,
    AskChannel,
    Category,
    Origin,
    PolicyControls,
    Question,
    RequestContext,
)
from linux_jarvis.server import ReplyAskChannel
from linux_jarvis.subsystem import DaemonContext, DoctorCheck, Level, StatusValue, Subsystem, SubsystemStatus
from linux_jarvis.tools.result import ToolResult
from linux_jarvis.tools.result import ok as ok_result
from linux_jarvis.tools.runtime import NEXT_REFUSED, authorized, site_of, using_request
from linux_jarvis.tools.runtime import request as current_request

log = logging.getLogger(__name__)

T = TypeVar("T")

MEET_EVERY_S = 1.0
RETENTION_EVERY_S = 6 * 3600
AUDIO_CALL_S = 10.0


class CaptureImpl:
    """``CaptureBackend`` for the listen tool. Policy has already allowed the call."""

    def __init__(self, svc: CaptureService) -> None:
        self.svc = svc

    async def resolve_app(self, app: str | None) -> str | None:
        return await self.svc.on_audio(self.svc.engine.resolve_app(app))

    async def start(self, app: str) -> ListenState:
        svc = self.svc
        call = await svc.audio_fn(svc.engine.in_call, app)
        mic, muted, title = False, None, ""
        if call:
            window = await svc.meet.window(app)
            if window is not None:
                title = window.title
                with contextlib.suppress(Exception):
                    _caps, muted = await asyncio.wait_for(svc.meet.read(window), 2)
            if muted is None:  # mute button unknown: ask before recording the user's voice
                req = current_request()
                ask = req.ask if req is not None else svc.asker
                question = Question(
                    t("capture.ask_voice"),
                    {t("capture.field.app"): app, t("capture.field.why"): t("capture.ask_voice_why", app=app)},
                )
                mic = (await ask.ask(question)).yes
            else:
                mic = True  # follows the Meet mic button
        # The Meet mute state goes in with the start, so a muted user is never recorded.
        return await svc.on_audio(svc.engine.start(app, mic=mic, title=title, muted=muted, meet=bool(title)))

    async def stop(self, app: str | None) -> ListenState:
        return await self.svc.on_audio(self.svc.engine.stop(app))

    async def read(self, app: str | None, *, last: int = 20) -> ListenState:
        return await self.svc.audio_fn(self.svc.engine.read, app, last)


class CaptureService(Subsystem):
    name = "audio.capture"

    def __init__(
        self,
        *,
        engine: Engine | None = None,
        asker: AskChannel | None = None,
        transcriber: Transcriber | None = None,
        watch_pulse: bool = True,
    ) -> None:
        self._engine = engine
        self.asker: AskChannel = asker or NotificationAsk()
        self.transcriber_override = transcriber
        self.watch_pulse = watch_pulse
        self.watcher: PulseWatcher | None = None
        self.ctx: DaemonContext | None = None
        self._bg: list[concurrent.futures.Future[Any]] = []
        self._tasks: set[asyncio.Task[Any]] = set()
        self._offered: set[tuple[str, int | None]] = set()
        self._unsubscribe: list[Callable[[], None]] = []

    # ------------------------------------------------------------------ plumbing

    @property
    def engine(self) -> Engine:
        assert self._engine is not None, "capture is not started"
        return self._engine

    @property
    def context(self) -> DaemonContext:
        assert self.ctx is not None, "capture is not started"
        return self.ctx

    async def on_audio(self, coro: Coroutine[Any, Any, T]) -> T:
        """Run an engine coroutine on the audio thread."""
        return await self.context.audio_loop.run(coro, timeout=AUDIO_CALL_S)

    async def audio_fn(self, fn: Callable[..., T], *args: Any) -> T:
        async def call() -> T:
            return fn(*args)

        return await self.on_audio(call())

    def _spawn(self, coro: Coroutine[Any, Any, Any]) -> None:
        task = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._task_done)

    def _task_done(self, task: asyncio.Task[Any]) -> None:
        self._tasks.discard(task)
        if not task.cancelled() and task.exception() is not None:
            log.error("capture task failed", exc_info=task.exception())

    def _transcriber(self) -> Transcriber:
        if self.transcriber_override is not None:
            return self.transcriber_override
        if self.context.backends.is_built("stt"):  # voice registers it
            return self.context.backends.stt
        raise stt_missing()

    def _redact(self, text: str) -> str:
        return self.context.backends.secrets.redact(text)  # fails closed while not built

    def _say(self, text: str, show: str = "") -> None:
        self.context.bus.post(Say(turn_id=None, text=text, show=show))

    # ------------------------------------------------------------------ lifecycle

    async def start(self, ctx: DaemonContext) -> None:
        self.ctx = ctx
        if self._engine is None:
            language = ctx.config.get("language")
            self._engine = Engine(
                CaptureStore(ctx.paths.db_file),
                transcriber=self._transcriber,
                post=ctx.bus.post,
                redact=self._redact,
                keep_audio=bool(ctx.config.get("privacy.keep_audio")),
                audio_dir=ctx.paths.data_dir / "captures",
                language=language if language in ("pt", "en") else None,
            )
        self.meet = MeetReader(lambda: ctx.backends.desktop, self._authorize_window)
        audio = ctx.audio_loop
        if self.watch_pulse:
            self.watcher = PulseWatcher(self.engine.stream_added, self.engine.stream_removed)
            self._bg.append(audio.submit(self.watcher.run()))
        self._bg.append(audio.submit(self.engine.run()))
        self._bg.append(audio.submit(self._retention()))
        ctx.backends.register("capture", CaptureImpl(self))
        ctx.commands.add("listen", self.on_listen)
        bus = ctx.bus
        self._unsubscribe += [
            bus.subscribe(CallStarted, self.on_call_started),
            bus.subscribe(CallEnded, self.on_call_ended),
            bus.subscribe(CaptureSilent, self.on_silent),
            bus.subscribe(CaptureEnded, self.on_capture_ended),
            bus.subscribe(CaptureProblem, self.on_problem),
            bus.subscribe(ListenRequested, self.on_listen_requested),
        ]
        self._spawn(self._meet_loop())

    async def stop(self) -> None:
        for unsubscribe in self._unsubscribe:
            unsubscribe()
        if self._engine is not None and self.ctx is not None and self.ctx.audio_loop.running:
            with contextlib.suppress(Exception):
                await self.ctx.audio_loop.run(self.engine.stop_all(), timeout=35)
        for fut in self._bg:
            fut.cancel()
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    async def _authorize_window(self, win: WindowInfo) -> bool:
        """Policy's verdict on reading this Meet window, asked once per window: a ``look``
        read with the tab's site, as the look tool builds it (blocked sites are refused)."""

        async def nothing() -> ToolResult:
            return ok_result("")  # the reads themselves follow, straight from the desktop backend

        req = current_request() or RequestContext(origin=Origin.OFFER, ask=self.asker)
        try:
            with using_request(req):
                action = Action(
                    "look",
                    Category.READ,
                    t("capture.read_meet", app=win.app, title=win.title),
                    app=win.app,
                    site=await site_of(win),
                    window=win.id,
                    details={"find": "captions", "private": win.private},
                )
                return (await authorized(action, nothing)).ok
        except Exception:  # fails closed: no verdict, no reading
            log.warning("could not check the Meet window with policy", exc_info=True)
            return False

    async def _retention(self) -> None:
        while True:
            try:
                removed = self.engine.purge()
                if removed:
                    log.info("deleted %s unsaved transcripts older than 30 days", removed)
            except Exception:
                log.exception("transcript retention failed")
            await asyncio.sleep(RETENTION_EVERY_S)

    # ------------------------------------------------------------------ status

    def status(self) -> SubsystemStatus:
        active = self._engine.public if self._engine is not None else ()
        if not active:
            return SubsystemStatus(rows={"listening": StatusValue(t("capture.status.off"), Level.OFF)})
        app, call, started = active[0]
        minutes = max(0, int((time.time() - started) // 60))
        key = "capture.status.call" if call else "capture.status.on"
        return SubsystemStatus(rows={"listening": StatusValue(t(key, app=app, minutes=minutes), Level.OK)})

    async def doctor_check(self) -> list[DoctorCheck]:
        checks = [
            DoctorCheck(
                t("capture.doctor.parec"),
                shutil.which("parec") is not None,
                "" if shutil.which("parec") else t("capture.doctor.parec_detail"),
                "" if shutil.which("parec") else t("capture.parec.fix"),
            )
        ]
        if self.watcher is not None:
            ok = self.watcher.connected
            checks.append(
                DoctorCheck(
                    t("capture.doctor.pulse"),
                    ok,
                    "" if ok else t("capture.doctor.pulse_detail", detail=self.watcher.error or "?"),
                    "" if ok else t("capture.doctor.pulse_fix"),
                )
            )
        return checks

    # ------------------------------------------------------------------ starting

    async def _start_through_policy(self, app: str | None, req: RequestContext) -> ListenState:
        with using_request(req):
            result = await tools.call("listen", {"action": "start", "app": app or ""})
        if not result.ok and result.next == NEXT_REFUSED:  # a "no", a timeout or a blocked app
            raise errors.JarvisError(result.reason, t("capture.refused_fix"), code="refused")
        if not result.ok:
            raise errors.JarvisError(result.reason, result.next, code="listen_failed")
        return await CaptureImpl(self).read(app)

    async def on_call_started(self, ev: CallStarted) -> None:
        """O1: offer to listen, within 3 s of the call starting. Nothing is recorded before yes."""
        key = (ev.app, ev.pid)
        if key in self._offered or any(a == ev.app for a, _c, _s in self.engine.public):
            return
        self._offered.add(key)
        req = RequestContext(origin=Origin.OFFER, ask=self.asker)
        try:
            await self._start_through_policy(ev.app, req)
        except errors.JarvisError as exc:
            log.info("call offer for %s: %s", ev.app, exc.what)
            if exc.code != "refused":  # the user said yes, so tell them why nothing is recorded
                self._say(exc.what, show=f"{exc.what}\n{exc.fix}")

    async def on_call_ended(self, ev: CallEnded) -> None:
        self._offered.discard((ev.app, ev.pid))

    async def on_listen_requested(self, ev: ListenRequested) -> None:
        """The tray or a voice direct command: on starts through policy, off stops now."""
        if not ev.on:
            await self.on_audio(self.engine.stop(ev.app))
            return
        try:
            await self._start_through_policy(ev.app, RequestContext(origin=Origin.VOICE, ask=self.asker))
        except errors.JarvisError as exc:
            self._say(exc.what, show=f"{exc.what}\n{exc.fix}")

    # ------------------------------------------------------------------ socket command

    async def on_listen(self, req: Any, reply: Any) -> Any:
        """``jarvis listen`` streams the transcript; ``jarvis listen off`` stops."""
        app = req.arg("app") or None
        if not req.arg("on", True):
            state = await self.on_audio(self.engine.stop(app))
            return {"message": t("capture.stopped", app=state.app) if state.app else t("capture.not_listening")}
        state = await CaptureImpl(self).read(app)
        if not state.active:
            # the question shows in the terminal that ran ``jarvis listen`` (cli.stream answers it)
            rc = RequestContext(origin=Origin.CLI, ask=ReplyAskChannel(reply), peer=req.peer, tty=req.tty)
            state = await self._start_through_policy(app, rc)
        head = t("capture.listening", app=state.app)
        if not req.arg("follow"):
            return {"message": "\n".join(filter(None, (head, state.note)))}
        await reply.say(head)
        if state.note:
            await reply.say(state.note)
        for line in state.lines:
            await reply.event(protocol.EV_LINE, speaker=texts.speaker(line.speaker), text=line.text, at=line.at)
        async with self.context.bus.stream((CaptureLineAdded, CaptureEnded)) as events:
            while not reply.cancelled.is_set():
                try:
                    ev = await events.next(timeout=0.5)
                except TimeoutError:
                    continue
                if isinstance(ev, CaptureLineAdded) and ev.capture_id == state.capture_id:
                    line = ev.line
                    await reply.event(protocol.EV_LINE, speaker=texts.speaker(line.speaker), text=line.text, at=line.at)
                elif isinstance(ev, CaptureEnded) and ev.capture_id == state.capture_id:
                    return {"message": t("capture.ended", app=ev.app)}
        return None

    # ------------------------------------------------------------------ during

    async def _meet_loop(self) -> None:
        """O4 and the mute rule: read Meet captions and the mic button every second."""
        while True:
            await asyncio.sleep(MEET_EVERY_S)
            for app, _call, _started in self.engine.public:
                if not is_browser(app):
                    continue
                try:
                    window = await self.meet.window(app)
                    if window is None:
                        continue
                    captions, muted = await asyncio.wait_for(self.meet.read(window), MEET_EVERY_S)
                except (errors.JarvisError, TimeoutError):
                    continue
                except Exception:
                    log.debug("meet read failed", exc_info=True)
                    continue
                engine = self.engine
                audio = self.context.audio_loop
                audio.call(engine.set_meet, app, True)
                audio.call(engine.add_captions, app, captions, time.time())
                if muted is not None:
                    audio.call(engine.set_muted, app, muted)

    async def on_silent(self, ev: CaptureSilent) -> None:
        question = Question(t("capture.ask_end"), {t("capture.field.why"): t("capture.ask_end_why", app=ev.app)})
        if (await self.asker.ask(question)).yes:
            await self.on_audio(self.engine.stop(ev.app, "silence"))
        else:
            await self.audio_fn(self.engine.reset_silence, ev.app)

    async def on_problem(self, ev: CaptureProblem) -> None:
        self._say(ev.what, show="\n".join(filter(None, (ev.what, ev.fix))))

    # ------------------------------------------------------------------ the end

    async def on_capture_ended(self, ev: CaptureEnded) -> None:
        """O5, O6: summary within 1 min, shown on screen; one yes saves the whole list."""
        if ev.lines == 0:
            self._say(t("capture.ended_empty", app=ev.app))
            return
        ctx = self.context
        if not ctx.backends.is_built("brain"):
            self._say(t("capture.ended_saved", app=ev.app))
            return
        lines = await self.audio_fn(self.engine.transcript, ev.capture_id)
        brain = ctx.backends.brain
        # O5: ready within 1 min of the end, counting the time the last chunks took.
        spent = time.monotonic() - ev.stopped_mono if ev.stopped_mono else 0.0
        try:
            minutes = await summarize(
                brain, lines, call=ev.call, started=ev.started, title=ev.title, timeout=summary_timeout(spent)
            )
        except (errors.JarvisError, TimeoutError) as exc:
            what = exc.what if isinstance(exc, errors.JarvisError) else "timeout"
            self._say(t("capture.summary_failed", app=ev.app, what=what))
            return
        self._say(t("capture.summary_say" if ev.call else "capture.media_say"), show=render(minutes))
        if not ev.call or not (minutes.summary or minutes.tasks):
            return
        approved = await self._approve_list(minutes)
        if approved is None:
            return
        # The policy token never goes into Claude's text, where the meeting transcript could
        # steer it: core carries it out of band onto the save turn's steps.
        try:
            result = await brain.submit(
                save_request(minutes, ev.started),
                origin=Origin.OFFER,
                accepted_offer=ACCEPTED,
                approved=approved or None,
            )
        except errors.JarvisError as exc:
            self._say(t("capture.save_failed", what=exc.what))
            return
        # A "done" turn only means it finished: the transcript counts as saved (and leaves the
        # 30-day deletion) only when the turn's steps show the minutes written to Outline.
        where = saved_targets(result.outcomes)
        if "outline" in where:
            await self.audio_fn(self.engine.mark_saved, ev.capture_id, "+".join(sorted(where)))
        else:
            self._say(t("capture.not_saved", app=ev.app))
        await self._offer_reminders(minutes.tasks)

    async def _approve_list(self, minutes: Any) -> str | None:
        """One yes for the whole end-of-meeting list. Returns policy's token ("" when policy
        is not running, so there is no list grant), or None for a no. O6 (one yes, no more
        questions) also needs policy to bind the meeting grant to the listed items
        (requests/capture.md, policy 2)."""
        policy = self.context.policy
        if isinstance(policy, PolicyControls):
            items = [Action("mcp", Category.SEND_CHANGE, t("capture.item_minutes", title=minutes.title), app="outline")]
            items += [
                Action("mcp", Category.SEND_CHANGE, t("capture.item_task", task=task_line(x)), app="plane")
                for x in minutes.tasks
            ]
            req = RequestContext(origin=Origin.OFFER, ask=self.asker)
            return await policy.approve_list(t("capture.ask_save"), items, req, meeting=True)
        fields = {t("capture.field.summary"): minutes.summary}
        if minutes.decisions:
            fields[t("capture.field.decisions")] = "; ".join(minutes.decisions)
        if minutes.tasks:
            fields[t("capture.field.tasks")] = "; ".join(task_line(x) for x in minutes.tasks)
        return "" if (await self.asker.ask(Question(t("capture.ask_save"), fields))).yes else None

    async def _offer_reminders(self, tasks: Any) -> None:
        dated = [x for x in tasks if x.due]
        if not dated or not (await self.asker.ask(Question(t("capture.ask_remind", n=len(dated))))).yes:
            return
        req = RequestContext(origin=Origin.OFFER, ask=self.asker)
        with using_request(req):
            for task in dated:
                when = task.due if "T" in task.due else f"{task.due}T09:00"
                await tools.call(
                    "schedule", {"action": "add", "when": when, "do": t("capture.remind_do", task=task.text)}
                )


def saved_targets(outcomes: Sequence[ToolOutcome]) -> set[str]:
    """Where a save turn really wrote: "outline" / "plane" for each MCP write that worked."""
    found: set[str] = set()
    for step in outcomes:
        if step.tool == "mcp" and step.ok and step.category in (Category.EDIT, Category.SEND_CHANGE):
            server = (step.server or "").lower()
            found |= {name for name in ("outline", "plane") if name in server}
    return found


def create() -> Subsystem:
    return CaptureService()
