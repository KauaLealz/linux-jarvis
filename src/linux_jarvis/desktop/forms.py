"""What a Gmail Send or a Calendar Save is about to do, read from the window's list (E2, E4).

Plan 686-693: before an e-mail goes, the question shows recipient, subject and text;
before an event is saved, date, time and guests. ``plan_act`` reads them here from the
same list the click is classified on, and hands them to ``tools/act.py`` under the
``email.*`` / ``event.*`` keys of ``ActPlan.fields``; the tool turns them into the
browser module's ``email_fields`` / ``event_fields`` (desktop may not import it). When the
values cannot be read, the question says so instead of showing nothing.

shortcut: element names are matched by words (pt/en) on what Gmail and Calendar expose to
the accessibility tree; not checked against the live sites (no Google account in the
isolated session). Evolve with a real dump of both pages.
Pure Python (no gi).
"""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Callable, Sequence

from linux_jarvis.desktop.model import Element, Listing, fold

GMAIL = "mail.google.com"
CALENDAR = "calendar.google.com"
SEND_WORDS = ("send", "enviar")
SAVE_WORDS = ("save", "salvar")

_EMAIL = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
#: First word of a recipient field or label ("To recipients", "Para", "Cc", "Cco").
_TO = ("to", "para", "destinatarios", "recipients")
_CC = ("cc",)
_BCC = ("bcc", "cco")
_SUBJECT = ("subject", "assunto")
_BODY = ("message body", "corpo da mensagem", "body", "corpo", "mensagem")
_TITLE = ("title", "titulo", "add title", "adicionar titulo")
_START_DATE = ("start date", "data de inicio")
_END_DATE = ("end date", "data de termino", "data final")
_START_TIME = ("start time", "hora de inicio", "horario de inicio")
_END_TIME = ("end time", "hora de termino", "horario de termino")
_GUESTS = ("guests", "convidados", "add guests", "adicionar convidados")
_MONTHS = {
    "jan": 1, "fev": 2, "feb": 2, "mar": 3, "abr": 4, "apr": 4, "mai": 5, "may": 5, "jun": 6, "jul": 7,
    "ago": 8, "aug": 8, "set": 9, "sep": 9, "out": 10, "oct": 10, "nov": 11, "dez": 12, "dec": 12,
}  # fmt: skip


def _is(name: str, words: Sequence[str]) -> bool:
    """The element's name is one of ``words`` (folded, without a trailing colon)."""
    return fold(name).strip().rstrip(":").strip() in words


def _first_word(name: str, words: Sequence[str]) -> bool:
    return any(fold(name).strip().startswith(w) for w in words)


def _lead(name: str, words: Sequence[str]) -> bool:
    """A short label whose first word is one of ``words`` ("Para destinatários", "Cc")."""
    tokens = fold(name).replace(":", " ").split()
    return 0 < len(tokens) <= 3 and tokens[0] in words


def _text(el: Element) -> str:
    return (el.value or "").strip()


def is_click_on(listing: Listing, number: int, words: Sequence[str]) -> bool:
    """``number`` is a button whose name starts with one of ``words`` ("Enviar ‪(Ctrl-Enter)‬")."""
    el = listing.get(number)
    return el is not None and el.role in ("button", "menuitem", "link") and _first_word(el.name, words)


def _inside(listing: Listing, root: int) -> list[int]:
    """Numbers of the elements under ``root`` (0 = the whole window), in reading order. The
    walk is depth first, so a subtree is the run of elements right after its root."""
    if root == 0:
        return list(range(1, len(listing.elements) + 1))
    members = {root}
    for n in range(root + 1, len(listing.elements) + 1):
        if listing.elements[n - 1].parent not in members:
            break
        members.add(n)
    return sorted(members - {root})


def _form(listing: Listing, button: int, has: Callable[[Element], bool]) -> list[int]:
    """The smallest container of the button that holds an element ``has`` accepts (Gmail
    may show several compose boxes; only the one with this Send button counts)."""
    el, seen = listing.get(button), 0
    while el is not None and el.parent and seen < 40:
        inside = _inside(listing, el.parent)
        if any(has(listing.elements[n - 1]) for n in inside):
            return inside
        el, seen = listing.get(el.parent), seen + 1
    return _inside(listing, 0)


def compose(listing: Listing, button: int, full_text: Callable[[int], str]) -> dict[str, str] | None:
    """``email.to/cc/bcc/subject/text`` of the compose box around the Send button, or None
    when the recipients or the subject cannot be found. ``full_text(n)`` reads a field's
    whole text (the list keeps only its start)."""
    numbers = _form(listing, button, lambda e: e.role == "field" and _is(e.name, _SUBJECT))
    buckets: dict[str, list[str]] = {"to": [], "cc": [], "bcc": []}
    bucket: str | None = None
    subject: str | None = None
    text: str | None = None
    for n in numbers:
        el = listing.elements[n - 1]
        if _is(el.name, _SUBJECT):
            subject, bucket = full_text(n).strip() if el.role == "field" else _text(el), None
            continue
        if el.role == "field" and (el.multiline or _is(el.name, _BODY)) and subject is not None:
            text = full_text(n).strip()
            continue
        for key, words in (("to", _TO), ("cc", _CC), ("bcc", _BCC)):
            if _lead(el.name, words):
                bucket = key
        if bucket is not None:
            for found in _EMAIL.findall(f"{el.name} {el.value or ''}"):
                if found not in buckets[bucket]:
                    buckets[bucket].append(found)
    if subject is None or not buckets["to"]:
        return None
    return {
        "email.to": ", ".join(buckets["to"]),
        "email.cc": ", ".join(buckets["cc"]),
        "email.bcc": ", ".join(buckets["bcc"]),
        "email.subject": subject,
        "email.text": text or "",
    }


def parse_date(text: str, today: dt.date) -> dt.date | None:
    """ "28 de dez. de 2026", "seg., 28 de dez.", "Dec 28, 2026", "Monday, December 28",
    "28/12/2026", "2026-12-28". Without a year: the next such day from ``today``."""
    folded = fold(text)
    if m := re.search(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b", folded):
        return _date(int(m[1]), int(m[2]), int(m[3]))
    if m := re.search(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b", folded):
        return _date(int(m[3]), int(m[2]), int(m[1]))
    month = next((v for k, v in _MONTHS.items() if re.search(rf"\b{k}", folded)), None)
    day = re.search(r"\b(\d{1,2})\b(?!:)", folded)
    if month is None or day is None:
        return None
    year = re.search(r"\b(\d{4})\b", folded)
    if year:
        return _date(int(year[1]), month, int(day[1]))
    found = _date(today.year, month, int(day[1]))
    if found is not None and found < today:
        found = _date(today.year + 1, month, int(day[1]))
    return found


def _date(y: int, m: int, d: int) -> dt.date | None:
    try:
        return dt.date(y, m, d)
    except ValueError:
        return None


def parse_time(text: str) -> dt.time | None:
    """ "10:00", "10:30pm", "10 PM", "22h30"."""
    folded = fold(text).replace(" ", "")
    m = re.search(r"\b(\d{1,2})(?:[:h](\d{2}))?(am|pm)?\b", folded)
    if m is None or (m[2] is None and m[3] is None):
        return None
    hour, minute = int(m[1]), int(m[2] or 0)
    if m[3] == "pm" and hour < 12:
        hour += 12
    if m[3] == "am" and hour == 12:
        hour = 0
    return dt.time(hour, minute) if hour < 24 and minute < 60 else None


def event(listing: Listing, button: int, today: dt.date) -> dict[str, str] | None:
    """``event.title/start/end/guests`` (ISO dates) of the event form, or None when the
    title or the start date cannot be read."""
    numbers = _form(listing, button, lambda e: e.role == "field" and _is(e.name, _TITLE))
    title: str | None = None
    raw: dict[str, str] = {}
    guests: list[str] = []
    in_guests = False
    pending: str | None = None  # a label read; its value is the next element with text
    for n in numbers:
        el = listing.elements[n - 1]
        if el.role == "field" and _is(el.name, _TITLE):
            title = _text(el)
            continue
        label = next(
            (
                k
                for k, w in (("sd", _START_DATE), ("ed", _END_DATE), ("st", _START_TIME), ("et", _END_TIME))
                if _is(el.name, w)
            ),
            None,
        )
        if label is not None and label not in raw:
            pending = None
            if _text(el):
                raw[label] = _text(el)
            else:
                pending = label
        elif pending is not None and (_text(el) or el.name.strip()):
            raw[pending], pending = _text(el) or el.name.strip(), None
        if _is(el.name, _GUESTS):
            in_guests = True
        elif el.role == "heading":
            in_guests = False
        if in_guests:
            guests += [g for g in _EMAIL.findall(f"{el.name} {el.value or ''}") if g not in guests]
    start_day = parse_date(raw.get("sd", ""), today)
    if not title or start_day is None:
        return None
    end_day = parse_date(raw.get("ed", ""), today) or start_day
    start_t, end_t = parse_time(raw.get("st", "")), parse_time(raw.get("et", ""))
    if start_t is not None:
        start = dt.datetime.combine(start_day, start_t).isoformat()
        end = dt.datetime.combine(end_day, end_t).isoformat() if end_t is not None else ""
    else:  # an all-day event: Calendar's end day is the last day, the link's the day after
        start, end = start_day.isoformat(), (end_day + dt.timedelta(days=1)).isoformat()
    return {"event.title": title, "event.start": start, "event.end": end, "event.guests": ", ".join(guests)}
