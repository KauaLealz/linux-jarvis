"""Contract of the schedule backend: reminders and routines (K09, K24, K30).

Registered with ``ctx.backends.register("schedule", impl)``. When a reminder is due
the subsystem posts ``ReminderDue`` (informational) and runs its ``do`` text itself as a
request, ``brain.submit(do, origin="schedule")``: every reminder is a request, so every
step is checked again when it runs (plan 1058-1060). Core never runs ``ReminderDue.do``.
Reminders live in schedule.db, owned by APScheduler (plan 2367).

Owner of this file: foundation (K02). Shared contract.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Protocol, runtime_checkable

from linux_jarvis import errors

ScheduleAction = Literal["add", "list", "cancel"]


@dataclass(frozen=True)
class Reminder:
    id: str
    do: str  # the request to run when due ("Remind the user to call Ana")
    when: str  # ISO 8601 local time of the next run
    repeat: str | None = None  # "daily", "weekdays", "weekly", cron-like "0 8 * * 1-5"


@runtime_checkable
class ScheduleBackend(Protocol):
    async def add(self, *, when: str, do: str, repeat: str | None, external_text: bool = False) -> Reminder:
        """``when``: ISO 8601 local time ("2026-12-28T15:00") or relative ("in 20m").
        ``external_text``: the request that added it had read someone else's text; the run
        keeps that mark, so send, publish, install and delete still ask (plan 1105-1109)."""
        ...

    async def list(self) -> list[Reminder]: ...

    async def cancel(self, id: str) -> Reminder | None: ...


class NotBuiltSchedule:
    def _nb(self) -> errors.JarvisError:
        return errors.not_built("feature.schedule")

    async def add(self, *, when: str, do: str, repeat: str | None, external_text: bool = False) -> Reminder:
        raise self._nb()

    async def list(self) -> list[Reminder]:
        raise self._nb()

    async def cancel(self, id: str) -> Reminder | None:
        raise self._nb()
