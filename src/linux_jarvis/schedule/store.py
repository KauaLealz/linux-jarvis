"""The schedule backend: APScheduler 3.11 jobs in schedule.db, and what happens when one is due.

``misfire_grace_time=None`` + ``coalesce``: a reminder missed while the PC was off runs
once at boot (the 3.x default of 1 s silently drops it; docs/dev/libraries-desktop-audio.md
section 14). Jobs are pickled, so the job function is the importable ``store:fire`` with
plain string arguments, and it finds the running backend through ``_active``.

When an item is due (plan 1038-1061, 1117-1118), ``ReminderDue`` goes on the bus and its
``do`` text runs as a request, ``brain.submit(do, origin=SCHEDULE)``: every reminder is a
request ("Remind the user to call Ana"), so every step is checked again now; a step that
needs a yes and gets no answer does not happen and shows in the log (policy does that).
A reminder added while the external-text mark was on runs with the mark on (plan
1105-1109), so an injected page cannot get a send past the yes by scheduling it.
Locked screen: it waits for the unlock, with no details on the lock screen. Then a
notification shows what it did (held until the unlock if the screen locked meanwhile).
Without Claude the notification still carries the ``do`` text, so the user is reminded.

The lock state is asked again just before each delivery (``probe_lock``, see lock.py).
What waits for the unlock is a paused one-shot copy of the job in schedule.db
(``r1.held``, or ``r1.done`` for a result to show), so it survives a restart at the lock
screen, and a repeating routine keeps at most one waiting run.

Owner: schedule (K09, K24, K30).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
from collections.abc import Awaitable, Callable, Coroutine
from datetime import datetime, time, tzinfo
from pathlib import Path
from typing import Any

from apscheduler.events import EVENT_JOB_MISSED, EVENT_JOB_SUBMITTED, JobEvent, JobSubmissionEvent
from apscheduler.jobstores.sqlalchemy import SQLAlchemyJobStore
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.date import DateTrigger

from linux_jarvis import errors, i18n
from linux_jarvis.core.api import BrainBackend
from linux_jarvis.core.events import EventBus, ReminderDue
from linux_jarvis.i18n import t
from linux_jarvis.policy.types import Origin
from linux_jarvis.schedule import text as _text  # noqa: F401  (registers the strings)
from linux_jarvis.schedule.api import Reminder
from linux_jarvis.schedule.briefs import MAX_DO, MORNING_ID, MORNING_REQUEST, task_context
from linux_jarvis.schedule.notify import Notifier
from linux_jarvis.schedule.when import Repeat, human_time, iso_local, parse_repeat, parse_when
from linux_jarvis.tools.backends import Backends

log = logging.getLogger(__name__)

FIRE = "linux_jarvis.schedule.store:fire"
LAST_CHARS = 300  # what a routine did, kept with the job and shown by list
NOTIFY_CHARS = 1000

_active: Schedule | None = None


HELD = ".held"  # job id suffix: a delivery waiting for the unlock
DONE = ".done"  # job id suffix: a routine's result waiting for the unlock


async def fire(
    reminder_id: str,
    do: str,
    created: str = "",
    repeat: str = "",
    last: str = "",
    held: str = "",
    notice: str = "",
    external: str = "",
) -> None:
    """The job function APScheduler stores by reference. Plain arguments only."""
    if _active is None:
        log.warning("reminder %s due with no schedule running", reminder_id)
        return
    if notice:
        await _active.show_notice(reminder_id, notice)
    else:
        await _active.deliver(reminder_id, do, created=created, held=bool(held), external_text=bool(external))


def _internal(job_id: str) -> bool:
    """Jobs that are not the user's reminders: the morning summary and held copies."""
    return job_id == MORNING_ID or job_id.endswith((HELD, DONE))


# --------------------------------------------------------------------------- triggers

_DOW_NAMES = ("sun", "mon", "tue", "wed", "thu", "fri", "sat")


def crontab_weekdays(field: str) -> str:
    """Standard crontab day-of-week (0 or 7 = Sunday) -> APScheduler 3 names.

    APScheduler 3 reads 0 as Monday (its from_crontab warns about it), so "0 8 * * 1-5"
    would run Tuesday to Saturday. Numbers are expanded to names; names pass through.
    """
    if not re.fullmatch(r"[\d*,/\-]+", field):
        return field
    days: set[int] = set()
    for part in field.split(","):
        rng, _, step_s = part.partition("/")
        step = int(step_s) if step_s else 1
        if rng == "*":
            lo, hi = 0, 6
        elif "-" in rng:
            lo_s, hi_s = rng.split("-", 1)
            lo, hi = int(lo_s), int(hi_s)
        else:
            lo = hi = int(rng)
            if step_s:
                hi = 7
        if not (0 <= lo <= 7 and 0 <= hi <= 7 and lo <= hi and step > 0):
            raise ValueError(f"bad day of week {field!r}")
        days.update(d % 7 for d in range(lo, hi + 1, step))
    if days == set(range(7)):
        return "*"
    return ",".join(_DOW_NAMES[d] for d in sorted(days))


def make_trigger(moment: datetime, repeat: Repeat | None, tz: tzinfo) -> DateTrigger | CronTrigger:
    moment = moment.replace(microsecond=0)  # cron fields have whole seconds; start_date must not be later
    if repeat is None:
        return DateTrigger(run_date=moment, timezone=tz)
    at = {"hour": moment.hour, "minute": moment.minute, "second": moment.second}
    if repeat.kind == "daily":
        return CronTrigger(**at, start_date=moment, timezone=tz)
    if repeat.kind == "weekdays":
        return CronTrigger(day_of_week="mon-fri", **at, start_date=moment, timezone=tz)
    if repeat.kind == "weekly":
        return CronTrigger(day_of_week=_DOW_NAMES[(moment.weekday() + 1) % 7], **at, start_date=moment, timezone=tz)
    minute, hour, day, month, dow = repeat.cron.split()
    return CronTrigger(
        minute=minute,
        hour=hour,
        day=day,
        month=month,
        day_of_week=crontab_weekdays(dow),
        start_date=moment,
        timezone=tz,
    )


# --------------------------------------------------------------------------- backend


class Schedule:
    """Implements ``ScheduleBackend``. ``start()`` and every method run on the core loop."""

    def __init__(
        self,
        *,
        db: Path,
        bus: EventBus,
        backends: Backends,
        notifier: Notifier,
        tz: tzinfo | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        if tz is None:
            from tzlocal import get_localzone

            tz = get_localzone()
        self.db = db
        self.tz: tzinfo = tz
        self._now = now or (lambda: datetime.now(self.tz))
        self.bus = bus
        self.backends = backends
        self.notifier = notifier
        self.locked = False
        self.probe_lock: Callable[[], Awaitable[bool | None]] | None = None  # asks the screen saver now
        self._tasks: set[asyncio.Task[None]] = set()
        self._run_times: dict[str, datetime] = {}  # job id -> the run time being delivered
        self.scheduler = AsyncIOScheduler(
            jobstores={"default": SQLAlchemyJobStore(url=f"sqlite:///{db}")},
            job_defaults={"misfire_grace_time": None, "coalesce": True, "max_instances": 1},
            timezone=tz,
        )
        self.scheduler.add_listener(self._on_job_event, EVENT_JOB_SUBMITTED | EVENT_JOB_MISSED)

    # ----------------------------------------------------------------- lifecycle

    def start(self, *, paused: bool = False) -> None:
        """Overdue jobs run on the next loop iteration, or on ``resume()`` when ``paused``."""
        global _active
        try:
            self.db.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            _active = self
            self.scheduler.start(paused=paused)
        except Exception as exc:
            _active = None
            raise _store_error(exc, self.db) from exc

    async def stop(self) -> None:
        global _active
        if self.scheduler.running:
            self.scheduler.shutdown(wait=False)
            await asyncio.sleep(0)  # AsyncIOScheduler shuts down from a loop callback
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        if _active is self:
            _active = None

    def resume(self) -> None:
        if self.scheduler.running:
            self.scheduler.resume()

    def wakeup(self) -> None:
        """Look at the jobs again now (after a resume or a clock jump)."""
        if self.scheduler.running:
            self.scheduler.wakeup()

    # ----------------------------------------------------------------- ScheduleBackend

    async def add(self, *, when: str, do: str, repeat: str | None, external_text: bool = False) -> Reminder:
        do = do.strip()
        if not do or len(do) > MAX_DO:
            raise errors.JarvisError(t("schedule.err.do.what", n=len(do), max=MAX_DO), t("schedule.err.do.fix"))
        now = self._now()
        try:
            moment = parse_when(when, now)
        except ValueError as exc:
            raise errors.JarvisError(
                t("schedule.err.when.what", when=when, detail=str(exc)), t("schedule.err.when.fix"), code="bad_time"
            ) from exc
        try:
            rule = parse_repeat(repeat)
            trigger = make_trigger(moment, rule, self.tz)
        except ValueError as exc:
            raise errors.JarvisError(
                t("schedule.err.repeat.what", repeat=repeat), t("schedule.err.repeat.fix"), code="bad_repeat"
            ) from exc
        rid = self._next_id()
        kwargs = {"reminder_id": rid, "do": do, "created": iso_local(now), "repeat": rule.label if rule else ""}
        if external_text:  # someone else's text may have asked for it: the run keeps the mark
            kwargs["external"] = "1"
        job = self.scheduler.add_job(FIRE, trigger, id=rid, kwargs=kwargs, replace_existing=False)
        log.info("scheduled %s (%s)", rid, kwargs["repeat"] or "once")
        return self._reminder(job)

    async def list(self) -> list[Reminder]:
        return [self._reminder(j) for j in self._jobs()]

    async def cancel(self, id: str) -> Reminder | None:
        id = id.strip()
        job = None if _internal(id) else self.scheduler.get_job(id)
        if job is None:
            return None  # the morning summary is turned off in config.toml, not here
        reminder = self._reminder(job)
        job.remove()
        if self.scheduler.get_job(id + HELD) is not None:
            self.scheduler.remove_job(id + HELD)  # its run waiting for the unlock goes too
        log.info("cancelled %s", job.id)
        return reminder

    # ----------------------------------------------------------------- extras (status, socket)

    def last_run(self, id: str) -> str:
        job = self.scheduler.get_job(id)
        return str(job.kwargs.get("last", "")) if job is not None else ""

    def next_due(self) -> tuple[int, datetime | None]:
        jobs = self._jobs()
        return len(jobs), (jobs[0].next_run_time if jobs else None)

    def status_text(self) -> str:
        n, nxt = self.next_due()
        if n == 0 or nxt is None:
            return t("schedule.status.none")
        return t("schedule.status.count", n=n, when=human_time(nxt, self._now(), i18n.language()))

    def sync_morning(self, at: time | None) -> None:
        """Keep the morning-summary job in line with config.toml. An unchanged job is left
        alone, so a summary missed while the PC was off still runs at boot."""
        job = self.scheduler.get_job(MORNING_ID)
        if at is None:
            if job is not None:
                job.remove()
            return
        trigger = CronTrigger(hour=at.hour, minute=at.minute, timezone=self.tz)
        if job is not None and str(job.trigger) == str(trigger):
            return
        kwargs = {"reminder_id": MORNING_ID, "do": "", "created": iso_local(self._now()), "repeat": "daily"}
        self.scheduler.add_job(FIRE, trigger, id=MORNING_ID, kwargs=kwargs, replace_existing=True)
        log.info("morning summary at %s", at.strftime("%H:%M"))

    def set_locked(self, locked: bool) -> None:
        self.locked = locked
        if not locked:
            self._release_held()

    async def is_locked(self) -> bool:
        """Ask the screen saver now when it can be asked; else the last ``ScreenLocked``."""
        if self.probe_lock is not None:
            state = await self.probe_lock()
            if state is not None and state != self.locked:
                self.set_locked(state)
        return self.locked

    # ----------------------------------------------------------------- delivery

    async def deliver(
        self, rid: str, do: str, *, created: str = "", held: bool = False, external_text: bool = False
    ) -> None:
        due = self._run_times.pop(rid + HELD if held else rid, None) or self._now()
        late = max(0.0, (self._now() - due).total_seconds())
        request = MORNING_REQUEST if rid == MORNING_ID else do
        if not held:  # a held copy was announced when it came due
            self.bus.post(ReminderDue(reminder_id=rid, text=self._label(rid, do), do=request, late_seconds=late))
        log.info("due %s (%.0f s late%s)", rid, late, ", after the unlock" if held else "")
        self._spawn(self._run(rid, do, request, created=created, due=due, late=late, external_text=external_text))

    async def show_notice(self, rid: str, notice: str) -> None:
        """A routine's result that waited for the unlock."""
        title, _, body = notice.partition("\n")
        if await self.is_locked():
            self._hold(rid, "", "", self._run_times.pop(rid + DONE, None) or self._now(), notice=notice)
            return
        self._run_times.pop(rid + DONE, None)
        await self.notifier.notify(title, body)

    async def _run(
        self, rid: str, do: str, request: str, *, created: str, due: datetime, late: float, external_text: bool
    ) -> None:
        label = self._label(rid, do)
        if await self.is_locked():  # requests wait for the unlock (plan 1117); no details on the lock screen
            await self.notifier.notify(t("schedule.notify.task_title_locked"), t("schedule.notify.task_locked"))
            self._hold(rid, do, created, due, external_text=external_text)
            return
        if not self.backends.is_built("brain"):
            what = t("schedule.notify.no_brain", what=label)
            await self.notifier.notify(t("schedule.notify.task_failed", what=label), what)
            self._keep_last(rid, what)
            return
        brain: BrainBackend = self.backends.brain
        extra = task_context(created=created or "?", due=iso_local(due), late_minutes=int(late // 60))
        try:
            result = await brain.submit(
                request, origin=Origin.SCHEDULE, extra_context=extra, external_text=external_text
            )
        except errors.JarvisError as exc:
            await self.notifier.notify(t("schedule.notify.task_failed", what=label), f"{exc.what}\n{exc.fix}")
            self._keep_last(rid, exc.what)
            return
        except Exception as exc:
            log.exception("scheduled %s failed", rid)
            await self.notifier.notify(t("schedule.notify.task_failed", what=label), type(exc).__name__)
            self._keep_last(rid, type(exc).__name__)
            return
        said = "\n".join(p for p in (result.answer, *result.shown) if p).strip()
        title = t("schedule.notify.task_done" if result.state == "done" else "schedule.notify.task_failed", what=label)
        body = said[:NOTIFY_CHARS] or result.state
        self._keep_last(rid, f"{result.state}: {said[:LAST_CHARS]}")
        if await self.is_locked():  # the screen locked while it ran: show the result after the unlock
            await self.notifier.notify(t("schedule.notify.finished_locked_title"), t("schedule.notify.finished_locked"))
            self._hold(rid, "", created, self._now(), notice=f"{title}\n{body}")
            return
        await self.notifier.notify(title, body)

    # ----------------------------------------------------------------- helpers

    def _label(self, rid: str, do: str) -> str:
        return t("schedule.morning.label") if rid == MORNING_ID else do

    def _spawn(self, coro: Coroutine[Any, Any, None]) -> None:
        task = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _hold(
        self, rid: str, do: str, created: str, due: datetime, *, notice: str = "", external_text: bool = False
    ) -> None:
        """Keep a delivery (or a result) for the unlock: a paused one-shot job in schedule.db.

        One per job id, so a repeating routine that comes due five times while locked
        runs once after the unlock (coalesce); a newer result replaces an older one.
        """
        suffix = DONE if notice else HELD
        kwargs = {"reminder_id": rid, "do": do, "created": created, "held": "1", "notice": notice}
        if external_text:
            kwargs["external"] = "1"
        trigger = DateTrigger(run_date=due.replace(microsecond=0), timezone=self.tz)
        self.scheduler.add_job(FIRE, trigger, id=rid + suffix, kwargs=kwargs, replace_existing=True, next_run_time=None)
        log.info("%s waits for the unlock", rid + suffix)

    def _release_held(self) -> None:
        released = False
        for job in self.scheduler.get_jobs():
            if job.id.endswith((HELD, DONE)) and job.next_run_time is None:
                job.resume()  # the DateTrigger is in the past: it runs at once (no misfire grace)
                released = True
        if released:
            self.wakeup()

    def _keep_last(self, rid: str, text: str) -> None:
        """Keep what a repeating routine did with its job, for list (L3 "shows what it did")."""
        job = self.scheduler.get_job(rid)
        if job is not None:
            with contextlib.suppress(Exception):
                job.modify(kwargs={**job.kwargs, "last": text[:LAST_CHARS]})

    def _jobs(self) -> list[Any]:
        """The user's reminders and routines: not the morning summary (config.toml) or held copies."""
        jobs = [j for j in self.scheduler.get_jobs() if j.next_run_time is not None and not _internal(j.id)]
        return sorted(jobs, key=lambda j: j.next_run_time)

    def _next_id(self) -> str:
        # shortcut: the highest pending id + 1, so the id of a reminder that already ran can
        # come back; evolve to a stored counter if Claude ever cancels by a stale id.
        # Held copies count too, so a new r1 never replaces the old r1's waiting run.
        used = [int(m.group(1)) for j in self.scheduler.get_jobs() if (m := re.fullmatch(r"r(\d+)(?:\.\w+)?", j.id))]
        return f"r{max(used, default=0) + 1}"

    def _reminder(self, job: Any) -> Reminder:
        rid = job.id
        do = t("schedule.morning.label") if rid == MORNING_ID else str(job.kwargs.get("do", ""))
        when = iso_local(job.next_run_time.astimezone(self.tz)) if job.next_run_time else ""
        return Reminder(rid, do, when, str(job.kwargs.get("repeat", "")) or None)

    def _on_job_event(self, event: JobEvent) -> None:
        if isinstance(event, JobSubmissionEvent) and event.scheduled_run_times:
            self._run_times[event.job_id] = event.scheduled_run_times[-1]
        elif event.code == EVENT_JOB_MISSED:  # only with a grace time; ours is None
            log.warning("reminder %s was missed", event.job_id)


def _store_error(exc: Exception, path: Path) -> errors.JarvisError:
    return errors.JarvisError(
        t("schedule.err.store.what", detail=type(exc).__name__), t("schedule.err.store.fix", path=path), code="store"
    )
