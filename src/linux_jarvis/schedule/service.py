"""The schedule subsystem: backend slot "schedule", socket command "reminders", the
"reminders" status row ("2; o próximo às 15h", plan 506), resume handling and the
morning-summary job. Owner: schedule (K09, K24, K30).
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from linux_jarvis import errors
from linux_jarvis.core.events import DaemonReady, Resumed, ScreenLocked
from linux_jarvis.i18n import t
from linux_jarvis.schedule.briefs import MORNING_KEY, morning_option, parse_morning
from linux_jarvis.schedule.lock import ScreenLockWatch
from linux_jarvis.schedule.notify import DesktopNotify, Notifier
from linux_jarvis.schedule.store import Schedule
from linux_jarvis.schedule.wake import SleepWatch
from linux_jarvis.server import Reply, Request
from linux_jarvis.subsystem import (
    DaemonContext,
    DoctorCheck,
    Level,
    StatusValue,
    Subsystem,
    SubsystemStatus,
)

log = logging.getLogger(__name__)

READY_WAIT = 120.0  # seconds to wait for the other subsystems before delivering anyway


class ScheduleService(Subsystem):
    name = "schedule"

    def __init__(self, notifier: Notifier | None = None) -> None:
        self._notifier = notifier
        self.schedule: Schedule | None = None
        self.sleep: SleepWatch | None = None
        self.lock: ScreenLockWatch | None = None
        self._ctx: DaemonContext | None = None
        self._unsubscribe: list[Any] = []
        self._morning_problem = ""
        self._ready: asyncio.TimerHandle | None = None

    async def start(self, ctx: DaemonContext) -> None:
        self._ctx = ctx
        sched = Schedule(
            db=ctx.paths.schedule_db,
            bus=ctx.bus,
            backends=ctx.backends,
            notifier=self._notifier or DesktopNotify(),
        )
        sched.start(paused=True)  # resumed on DaemonReady, see _resume_when_ready
        self.schedule = sched
        self.lock = ScreenLockWatch(sched.set_locked)
        await self.lock.start()  # the state at boot, before any overdue reminder is delivered
        sched.probe_lock = self.lock.active
        if not self.lock.available:
            sched.set_locked(False)  # cannot ask: release what waited at the lock screen before a restart
        self._sync_morning()
        ctx.backends.register("schedule", sched)
        ctx.commands.add("reminders", self._cmd_reminders)
        self._unsubscribe = [
            ctx.bus.subscribe(ScreenLocked, lambda ev: sched.set_locked(ev.locked)),
            ctx.bus.subscribe(Resumed, self._on_resumed),
        ]
        self.sleep = SleepWatch(self._resume_seen)
        await self.sleep.start()
        self._unsubscribe.append(ctx.bus.subscribe(DaemonReady, lambda _ev: self._resume_when_ready()))
        self._ready = asyncio.get_running_loop().call_later(READY_WAIT, self._resume_when_ready)

    def _resume_when_ready(self) -> None:
        """Deliver reminders missed while the PC was off only after the later subsystems
        (voice, core) started and subscribed, on ``DaemonReady``; otherwise the boot delivery
        is lost on the bus. After READY_WAIT it resumes anyway (a daemon that never says ready).
        """
        if self.schedule is None or self._ready is None:
            return
        self._ready.cancel()
        self._ready = None
        self.schedule.resume()

    async def stop(self) -> None:
        if self._ready is not None:
            self._ready.cancel()
            self._ready = None
        for unsubscribe in self._unsubscribe:
            unsubscribe()
        if self.sleep is not None:
            await self.sleep.stop()
        if self.lock is not None:
            await self.lock.stop()
        if self.schedule is not None:
            await self.schedule.stop()

    # ----------------------------------------------------------------- resume

    def _resume_seen(self, from_signal: bool) -> None:
        if from_signal and self._ctx is not None:
            self._ctx.bus.post(Resumed())  # other modules reconnect on it; _on_resumed wakes us
        elif self.schedule is not None:
            self.schedule.wakeup()

    def _on_resumed(self, _ev: Resumed) -> None:
        if self.schedule is not None:
            self.schedule.wakeup()  # overdue reminders arrive now (plan 2662-2663)
            self._sync_morning()

    def _sync_morning(self) -> None:
        if self.schedule is None or self._ctx is None:
            return
        value = morning_option(self._ctx.config)
        try:
            at = parse_morning(value)
        except ValueError:
            self._morning_problem = str(value)
            log.warning("%s is not a time", MORNING_KEY)
            return
        self._morning_problem = ""
        self.schedule.sync_morning(at)

    # ----------------------------------------------------------------- socket

    async def _cmd_reminders(self, req: Request, reply: Reply) -> dict[str, Any]:
        """``{"cmd": "reminders"}`` lists; ``{"action": "cancel", "id": "r2"}`` cancels.
        Adding goes through the schedule tool, inside a request, so policy sees it."""
        assert self.schedule is not None
        action = str(req.arg("action", "list"))
        if action == "list":
            items = await self.schedule.list()
            rows = [
                {"id": r.id, "do": r.do, "when": r.when, "repeat": r.repeat, "last": self.schedule.last_run(r.id)}
                for r in items
            ]
            lines = [f"{r.id}  {r.when}{'  ' + r.repeat if r.repeat else ''}  {r.do}" for r in items]
            return {"reminders": rows, "message": "\n".join(lines) or t("schedule.list.none")}
        if action == "cancel":
            if req.peer.from_jarvis:
                raise errors.JarvisError(
                    t("schedule.err.from_jarvis.what"), t("schedule.err.from_jarvis.fix"), code="from_jarvis"
                )
            removed = await self.schedule.cancel(str(req.arg("id", "")))
            if removed is None:
                raise errors.bad_argument(f"no reminder {req.arg('id', '')}", "reminders")
            return {"cancelled": removed.id, "message": f"{removed.id}  {removed.do}"}
        raise errors.JarvisError(t("schedule.err.action.what", action=action), t("schedule.err.action.fix"))

    # ----------------------------------------------------------------- status

    def status(self) -> SubsystemStatus:
        if self.schedule is None:
            return SubsystemStatus(Level.OFF)
        try:
            text = self.schedule.status_text()
        except Exception as exc:  # a locked or broken schedule.db must not break the status screen
            return SubsystemStatus(Level.ERROR, f"reminders: {type(exc).__name__}")
        return SubsystemStatus(rows={"reminders": StatusValue(text)})

    async def doctor_check(self) -> list[DoctorCheck]:
        checks: list[DoctorCheck] = []
        if self.schedule is not None and self._ctx is not None:
            path = self._ctx.paths.schedule_db
            try:
                self.schedule.next_due()
                checks.append(DoctorCheck(t("schedule.doctor.store"), True, str(path)))
            except Exception as exc:
                err = errors.JarvisError(
                    t("schedule.err.store.what", detail=type(exc).__name__), t("schedule.err.store.fix", path=path)
                )
                checks.append(DoctorCheck(t("schedule.doctor.store"), False, err.what, err.fix))
            if self._morning_problem:
                checks.append(
                    DoctorCheck(
                        t("schedule.doctor.morning"),
                        False,
                        t("schedule.doctor.morning_bad", value=self._morning_problem),
                        t("schedule.doctor.morning_fix", path=self._ctx.config.path),
                    )
                )
        lock_ok = self.lock is not None and self.lock.available
        checks.append(
            DoctorCheck(
                t("schedule.doctor.lock"),
                lock_ok,
                "" if lock_ok else t("schedule.doctor.lock_off"),
                "" if lock_ok else t("schedule.doctor.lock_fix"),
            )
        )
        listening = self.sleep is not None and self.sleep.listening
        checks.append(
            DoctorCheck(
                t("schedule.doctor.sleep"),
                listening,
                "" if listening else t("schedule.doctor.sleep_off"),
                "" if listening else t("schedule.doctor.sleep_fix"),
            )
        )
        return checks


def create() -> Subsystem:
    return ScheduleService()
