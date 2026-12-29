"""The policy subsystem: installs the engine and serves mode, apps, log and undo.

Socket commands (cli.py sends them):

* ``mode``   {mode, for_seconds}            -> {"message", "mode", "until"|"pending"}
* ``apps``   {action: "list"} -> {"mode", "mode_until", "apps", "sites", "pending" (new apps),
             "confirming", "problems"}
             {action: "set", apps: {id: perm}, sites: {host: perm}, first_run} or
             {action: "set", name, permission ("" = ask first), site: bool} -> {"message", "pending"?}
* ``log``    {} -> {"lines"};  {follow: true} streams {"ev": "log", "line"} until Ctrl+C
* ``undo``   {} -> {"message"}; shell's undo steps run through the ``run`` tool

Background: picks up apps.toml edits and ends timed modes (every 2 s), purges actions
older than 30 days (at start and every 6 h). Owner: policy (K04).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from typing import Any

from linux_jarvis import errors
from linux_jarvis.core.events import (
    AppWindowOpened,
    AskAnswered,
    AskStarted,
    OfferMade,
    OfferReplied,
    RequestStarted,
    ScreenLocked,
)
from linux_jarvis.i18n import t
from linux_jarvis.policy import undo as undoing
from linux_jarvis.policy.engine import UNDOING, Engine, hhmm
from linux_jarvis.policy.log import RETENTION_DAYS, Row, action_line, answer_text, line
from linux_jarvis.policy.types import (
    AppPermission,
    AskChannel,
    Category,
    Decision,
    Mode,
    NoAskChannel,
    Origin,
    RequestContext,
)
from linux_jarvis.schedule.lock import ScreenLockWatch
from linux_jarvis.server import Reply, ReplyAskChannel, Request
from linux_jarvis.subsystem import DaemonContext, DoctorCheck, Level, StatusValue, Subsystem, SubsystemStatus

log = logging.getLogger(__name__)

POLL_SECONDS = 2.0
PURGE_SECONDS = 6 * 3600.0
FOLLOW_BACKLOG = 10


class PolicyService(Subsystem):
    name = "policy"

    def __init__(self, engine: Engine | None = None) -> None:
        self.engine = engine
        self.ctx: DaemonContext | None = None
        self._tasks: list[asyncio.Task[None]] = []
        self._unsubscribe: list[Any] = []
        self._offers: dict[int, str] = {}
        self.lock: ScreenLockWatch | None = None

    async def start(self, ctx: DaemonContext) -> None:
        self.ctx = ctx
        if self.engine is None:
            self.engine = Engine(ctx.paths, bus=ctx.bus, redact=self._redact)
        engine = self.engine
        engine.load()
        self._purge()
        ctx.set_policy(engine)
        for name, handler in (
            ("mode", self.on_mode),
            ("apps", self.on_apps),
            ("log", self.on_log),
            ("undo", self.on_undo),
        ):
            ctx.commands.add(name, handler)
        bus = ctx.bus
        self._unsubscribe += [
            bus.subscribe(ScreenLocked, self._on_locked),
            bus.subscribe(AskStarted, engine.on_ask_started),
            bus.subscribe(AskAnswered, engine.on_ask_answered),
            bus.subscribe(AppWindowOpened, self._on_window),
            bus.subscribe(RequestStarted, self._on_request),
            bus.subscribe(OfferMade, self._on_offer),
            bus.subscribe(OfferReplied, self._on_offer_reply),
        ]
        self._tasks.append(asyncio.ensure_future(self._poll()))
        engine.locked = None  # until the screen saver answers (or a ScreenLocked event comes)
        self._tasks.append(asyncio.ensure_future(self._watch_lock()))

    async def stop(self) -> None:
        for unsubscribe in self._unsubscribe:
            unsubscribe()
        if self.lock is not None:
            await self.lock.stop()
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        if self.engine is not None:
            for pending in list(self.engine.pending):
                if pending.task is not None:
                    pending.task.cancel()
            self.engine.log.close()

    def _redact(self, text: str) -> str:
        assert self.ctx is not None
        return self.ctx.backends.secrets.redact(text)

    @property
    def _engine(self) -> Engine:
        assert self.engine is not None
        return self.engine

    # ----------------------------------------------------------------- background

    async def _poll(self) -> None:
        last_purge = time.monotonic()
        while True:
            await asyncio.sleep(POLL_SECONDS)
            try:
                self._engine.refresh()
                self._engine.check_deadline()
                if time.monotonic() - last_purge > PURGE_SECONDS:
                    self._purge()
                    last_purge = time.monotonic()
            except Exception:
                log.exception("policy poll failed")

    def _purge(self) -> None:
        """Actions and their undo copies stay ``privacy.keep_conversations_days`` (plan 2411),
        the same days memory keeps requests: one setting for the whole history."""
        assert self.ctx is not None
        days = int(self.ctx.config.get("privacy.keep_conversations_days") or RETENTION_DAYS)
        self._engine.log.purge(days, undo_dir=self.ctx.paths.undo_dir)

    def _on_locked(self, ev: ScreenLocked) -> None:
        self._engine.locked = ev.locked

    async def _watch_lock(self) -> None:
        """Ask org.gnome.ScreenSaver ourselves (as schedule does): without the watch
        subsystem nobody posts ``ScreenLocked``. The answer at start only fills a state
        nobody set yet; later changes always apply. When it cannot be asked (not GNOME,
        no session bus) the screen counts as unlocked, like schedule."""
        engine = self._engine
        started = False

        def changed(locked: bool) -> None:
            if started or engine.locked is None:
                engine.locked = locked

        self.lock = ScreenLockWatch(changed)
        await self.lock.start()
        started = True
        if engine.locked is None:
            engine.locked = False

    def _on_window(self, ev: AppWindowOpened) -> None:
        if ev.is_new and ev.app not in self._engine.state.apps:
            self._engine.new_apps.setdefault(ev.app, ev.at)

    def _on_request(self, ev: RequestStarted) -> None:
        self._engine.log.publish(line(ev.at, "you", f"“{self._engine.safe(ev.text)}”"))

    def _on_offer(self, ev: OfferMade) -> None:
        self._offers[ev.offer_id] = ev.text

    def _on_offer_reply(self, ev: OfferReplied) -> None:
        text = self._offers.pop(ev.offer_id, "")
        if text:
            self._engine.log.publish(line(ev.at, "suggested", self._engine.safe(text), answer_text(ev.reply)))

    # ----------------------------------------------------------------- commands

    async def on_mode(self, req: Request, reply: Reply) -> dict[str, Any]:
        raw = str(req.arg("mode", ""))
        try:
            mode = Mode(raw)
        except ValueError:
            raise errors.bad_argument(t("policy.bad_mode", mode=raw), "mode") from None
        seconds = req.arg("for_seconds")
        seconds = float(seconds) if isinstance(seconds, (int, float)) and seconds > 0 else None
        return await self._engine.change_mode(mode, seconds=seconds, peer=req.peer)

    async def on_apps(self, req: Request, reply: Reply) -> dict[str, Any]:
        action = str(req.arg("action", "list"))
        engine = self._engine
        if action == "list":
            engine.refresh()
            st = engine.state
            return {
                "mode": st.mode.value,
                "mode_until": st.mode_until,
                "mode_before": st.mode_before.value if st.mode_before else None,
                "apps": {k: v.value for k, v in sorted(st.apps.items())},
                "sites": {k: v.value for k, v in sorted(st.sites.items())},
                "pending": sorted(a for a in engine.new_apps if a not in st.apps),  # new apps, no answer yet
                "confirming": [p.title for p in engine.pending],  # loosening waiting for a click
                "problems": engine.problems,
            }
        if action != "set":
            raise errors.bad_argument(t("policy.bad_apps_action", action=action), "apps")
        tables: dict[str, dict[str, AppPermission | None]] = {"apps": {}, "sites": {}}
        for key in ("apps", "sites"):
            raw = req.arg(key) or {}
            if not isinstance(raw, dict):
                raise errors.bad_argument(f"{key} must be an object", "apps")
            for name, perm in raw.items():
                tables[key][str(name)] = self._permission(perm)
        name = str(req.arg("name", "") or "").strip()
        if name:  # one app or site: {name, permission, site}
            tables["sites" if req.arg("site") else "apps"][name] = self._permission(req.arg("permission"))
        if not tables["apps"] and not tables["sites"]:
            raise errors.bad_argument("nothing to set: pass name and permission, or apps/sites", "apps")
        return await engine.change_permissions(
            tables["apps"], tables["sites"], peer=req.peer, first_run=bool(req.arg("first_run", False))
        )

    @staticmethod
    def _permission(raw: Any) -> AppPermission | None:
        if raw in (None, "", "pending"):  # "" or "pending": not decided, the app asks first
            return None
        try:
            return AppPermission(str(raw))
        except ValueError:
            raise errors.bad_argument(t("policy.bad_permission", perm=raw), "apps") from None

    async def on_log(self, req: Request, reply: Reply) -> dict[str, Any] | None:
        engine = self._engine
        if not req.arg("follow"):
            return {"lines": engine.log.history()}
        queue = engine.log.subscribe()
        try:
            for text in engine.log.history(FOLLOW_BACKLOG):
                await reply.event("log", line=text)
            while not reply.cancelled.is_set():
                getter = asyncio.ensure_future(queue.get())
                stop = asyncio.ensure_future(reply.cancelled.wait())
                done, _ = await asyncio.wait({getter, stop}, return_when=asyncio.FIRST_COMPLETED)
                stop.cancel()
                if getter in done:
                    await reply.event("log", line=getter.result())
                else:
                    getter.cancel()
        finally:
            engine.log.unsubscribe(queue)
        return None

    async def on_undo(self, req: Request, reply: Reply) -> dict[str, Any]:
        assert self.ctx is not None
        engine = self._engine
        row = engine.log.last_undoable()
        if row is None:
            return {"message": t("policy.undo.nothing")}
        if row.tool == "forget":  # forgetting deletes every copy (M1): there is none to put back
            return {"message": t("policy.undo.cannot_forget", summary=row.summary), "undone": False}
        if row.undo is None:
            key = "policy.undo.cannot_sent" if row.category == Category.SEND_CHANGE else "policy.undo.cannot"
            return {"message": t(key, summary=row.summary), "undone": False}
        ask: AskChannel = ReplyAskChannel(reply) if req.tty else NoAskChannel()
        steps = RequestContext(origin=Origin.CLI, ask=ask, peer=req.peer, tty=req.tty)

        async def shell(command: str) -> tuple[bool, str]:
            return await self._run_step(row, steps, command)

        message = await undoing.undo(row.undo, paths=self.ctx.paths, shell=shell)
        done = engine.log.insert(
            turn_id=None,
            tool="undo",
            app=row.app,
            category=Category(row.category),
            decision=Decision.AUTO,
            decided_by="from_jarvis" if req.peer.from_jarvis else "user",
            summary=t("policy.undo.done", summary=row.summary),
            undo={"undid": row.id},
            ok=True,
        )
        engine.log.publish(action_line(done))
        return {"message": message, "undone": True, "action": row.id}

    @staticmethod
    async def _run_step(row: Row, req: RequestContext, command: str) -> tuple[bool, str]:
        """One undo step through the ``run`` tool, so policy asks as for any command and
        the sandbox keeps Jarvis's config and the files that run on their own guarded."""
        from linux_jarvis import tools
        from linux_jarvis.tools import runtime

        marker = UNDOING.set(row.id)
        try:
            with runtime.using_request(req):
                result = await tools.call("run", {"command": command, "changes": True})
        finally:
            UNDOING.reset(marker)
        if not result.ok:
            return False, result.reason
        head, _, rest = result.text.partition("\n")
        return head.strip() == "exit: 0", f"{command}: {rest.strip() or head}"

    # ----------------------------------------------------------------- health

    def status(self) -> SubsystemStatus:
        engine = self.engine
        if engine is None:
            return SubsystemStatus(Level.OFF)
        st = engine.state
        mode = t(f"mode.{st.mode.value}")
        if st.mode_until:
            mode = t("policy.mode_for", mode=mode, time=hhmm(st.mode_until))
        waiting: list[str] = []
        new = sorted(a for a in engine.new_apps if a not in st.apps)
        if new:
            waiting.append(t("policy.status.waiting_apps", n=len(new), names=", ".join(new[:3])))
        if engine.pending:
            waiting.append(t("policy.status.waiting_click", n=len(engine.pending)))
        try:
            refused = engine.log.refused_today()
        except Exception:
            refused = 0
        level = Level.WARN if engine.problems else Level.OK
        return SubsystemStatus(
            level,
            engine.problems[0] if engine.problems else "",
            rows={
                "mode": StatusValue(mode, Level.WARN if st.mode is Mode.AUTO else Level.OK),
                "waiting": StatusValue(
                    "; ".join(waiting) or t("policy.status.nothing"), Level.WARN if waiting else Level.OK
                ),
            },
            today={"refused": refused},
        )

    async def doctor_check(self) -> list[DoctorCheck]:
        engine = self._engine
        assert self.ctx is not None
        checks = [
            DoctorCheck(
                t("policy.doctor.apps"),
                not engine.problems,
                "; ".join(engine.problems),
                t("policy.doctor.apps_fix", path=self.ctx.paths.apps_file) if engine.problems else "",
            )
        ]
        ok = False
        with contextlib.suppress(Exception):
            from desktop_notifier import Capability, DesktopNotifier

            caps = await asyncio.wait_for(DesktopNotifier(app_name="check").get_capabilities(), 3)
            ok = Capability.BUTTONS in caps
        checks.append(
            DoctorCheck(
                t("policy.doctor.notify"),
                ok,
                "" if ok else t("policy.doctor.notify_detail"),
                "" if ok else t("policy.doctor.notify_fix"),
            )
        )
        return checks


def create() -> Subsystem:
    return PolicyService()
