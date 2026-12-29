"""What a scheduled item says to Claude when it runs, and the morning-summary option.

Every due item is a request with origin "schedule" (plan 1038-1061): its ``do`` text is
what Claude does then ("Remind the user to call Ana", "Send the report"). There is no
reminder that only notifies; Claude decides how to remind. The morning summary (job
"morning", set in config.toml, L4) runs ``MORNING_REQUEST``.

Owner: schedule (K09, K24, K30).
"""

from __future__ import annotations

import re
from datetime import time
from typing import Any

MORNING_ID = "morning"
MAX_DO = 1000  # characters; a reminder is a sentence or two, not a document


def task_context(*, created: str, due: str, late_minutes: int) -> str:
    """Extra context for a scheduled request: why it runs now and who may be watching."""
    late = f" It is {late_minutes} min late: the computer was off, asleep or locked." if late_minutes >= 1 else ""
    # Neutral on purpose: the text was written by Claude when it called the schedule tool, maybe in a
    # turn that read web pages or e-mail, so it does not get the weight of the user's own words.
    return (
        f"This scheduled request was created on {created} to run at {due}; it is running now.{late} "
        "The user may be away from the computer. Do only what it asks. Anything that needs the user's yes "
        "is asked as usual; without an answer that step does not happen. "
        "End with one short sentence that says what you did."
    )


#: The morning summary (L4): appointments from the calendar in the browser, Plane tasks
#: through the MCP, e-mails that need a reply. Read only. Links from plan 2013-2015, without
#: the /u/N/ account index: Claude keeps the account of a Gmail or Calendar tab already open.
#: shortcut: no account option exists yet (links.py takes it as an argument, default 0);
#: evolve when the browser module gets one in config.toml.
MORNING_REQUEST = """\
Morning summary. Only read: do not send, create, change or delete anything.
For Gmail and Calendar use the Google account the user already has open in the browser: \
if a mail.google.com or calendar.google.com tab shows /u/N/, put the same /u/N/ in the links below.
1. Appointments: open https://calendar.google.com/calendar/r/day in the user's browser and \
list today's events with start time and title.
2. Tasks: with the Plane MCP, list the open work items assigned to the user that are due \
today, overdue or in progress. If the Plane MCP is not set up or fails, say so in one line.
3. E-mails: open https://mail.google.com/mail/#search/in%3Ainbox+is%3Aunread+newer_than%3A3d \
in the browser and keep only messages written by a person that ask the user something or wait \
for an answer (no newsletters, notifications or receipts). Sender and subject only; do not open \
attachments.
Speak at most three short sentences with what matters most today. Put the full list in \
<show>...</show>, grouped as Appointments, Tasks and E-mails. If a source fails, name it and \
go on with the others."""


# --------------------------------------------------------------------------- config

#: Option in config.toml: [schedule] morning_summary = "08:00" (or "off", the default).
MORNING_KEY = "schedule.morning_summary"
_HHMM = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")


def parse_morning(value: Any) -> time | None:
    """'08:00' -> 08:00, 'off'/''/None -> None. Raises ValueError for anything else."""
    if value is None or (isinstance(value, str) and value.strip().lower() in ("", "off")):
        return None
    m = _HHMM.match(str(value).strip())
    if not m:
        raise ValueError(str(value))
    return time(int(m.group(1)), int(m.group(2)))


def morning_option(config: Any) -> Any:
    """The raw option value (``"off"`` by default).

    shortcut: read at daemon start and on resume only; evolve when config gets a change event.
    """
    return config.get(MORNING_KEY)
