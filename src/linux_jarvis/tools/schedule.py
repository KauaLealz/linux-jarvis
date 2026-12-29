"""Tool ``schedule``: reminders and routines (plan 1789-1790, 1038-1061).

Category: edit (list: read). Scheduling allows nothing in advance: the task is
checked again when it runs. Owner: schedule (K09).
"""

from typing import Literal

from linux_jarvis.core.events import WatchFor
from linux_jarvis.policy.types import Action, Category
from linux_jarvis.schedule.api import Reminder
from linux_jarvis.tools.result import ToolResult, fail, ok
from linux_jarvis.tools.runtime import authorized, host, require_request, tool

AFTER_DOWNLOAD = "after download"


def _line(r: Reminder) -> str:
    return f"{r.id} at {r.when}{' repeat ' + r.repeat if r.repeat else ''}: {r.do}"


@tool
async def schedule(
    action: Literal["add", "list", "cancel"],
    when: str = "",
    do: str = "",
    repeat: str = "",
    id: str = "",
) -> ToolResult:
    """Reminders and routines, instead of waiting. add: when (local ISO time or "in 20m"),
    do (the request to run then, e.g. "Remind the user to call Ana"), optional repeat
    (daily, weekdays, weekly, cron). when "after download": do is the notice shown once the
    next download finishes. list; cancel by id."""
    backend = host().backends.schedule
    if action == "list":

        async def listing() -> ToolResult:
            items = await backend.list()
            return ok("\n".join(_line(r) for r in items) or "no reminders")

        return await authorized(Action("schedule", Category.READ, "list reminders"), listing)
    if action == "add" and when.strip().lower() == AFTER_DOWNLOAD:
        act = Action("schedule", Category.EDIT, f"notify after the next download: {do}", fields={"Do": do})
        req = require_request()

        async def arm() -> ToolResult:
            # Watch shows the notice once (L2, WatchFor.expires_in); no time job, so list does not show it.
            host().bus.post(WatchFor(kind="download", note=do.strip(), turn_id=req.turn_id))
            return ok("watching the Downloads folder; the notice shows when the next download finishes")

        return await authorized(act, arm)
    if action == "add":
        if not (when and do):
            return fail("add needs when and do", "Pass both.")
        act = Action("schedule", Category.EDIT, f"remind at {when}: {do}", fields={"When": when, "Do": do})
        req = require_request()

        async def add() -> ToolResult:
            # The mark goes with the reminder: text someone else wrote may have asked for it.
            added = await backend.add(when=when, do=do, repeat=repeat or None, external_text=req.external_text)
            return ok(f"scheduled {_line(added)}")

        return await authorized(act, add)
    if not id:
        return fail("cancel needs id", "Call schedule with action=list to see the ids.")
    act = Action("schedule", Category.EDIT, f"cancel reminder {id}")

    async def cancel() -> ToolResult:
        removed = await backend.cancel(id)
        return ok(f"cancelled {_line(removed)}") if removed else fail(f"no reminder {id}", "List them first.")

    return await authorized(act, cancel)


TOOL = schedule
