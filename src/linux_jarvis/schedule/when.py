"""Turn "em 20 minutos", "in 20m", "às 15h", "amanhã às 8h" or an ISO time into a moment,
and "daily", "dias úteis", "weekly" or a cron line into a repeat rule (plan L1, 1038-1061).

Pure functions: ``now`` is always passed in, so tests pin the clock. Raise ``ValueError``
with a short English reason; the backend turns it into a JarvisError (what + fix).
Owner: schedule (K09).
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, tzinfo
from typing import Literal

from linux_jarvis.i18n import t
from linux_jarvis.schedule import text as _text  # noqa: F401  (registers the strings)

#: Seconds an absolute time may be in the past and still count as "now" (clock skew,
#: the time Claude took to call the tool).
PAST_SLACK = 60.0
#: Time of day for "amanhã" or "segunda" without a time.
DEFAULT_TIME = time(9, 0)

_UNIT_SECONDS: dict[str, float] = {}
for _names, _secs in (
    (("s", "sec", "secs", "second", "seconds", "seg", "segs", "segundo", "segundos"), 1),
    (("m", "min", "mins", "minute", "minutes", "minuto", "minutos"), 60),
    (("h", "hr", "hrs", "hour", "hours", "hora", "horas"), 3600),
    (("d", "day", "days", "dia", "dias"), 86400),
    (("w", "week", "weeks", "semana", "semanas"), 604800),
):
    for _n in _names:
        _UNIT_SECONDS[_n] = _secs

_NUMBER_WORDS = {"a": 1, "an": 1, "one": 1, "um": 1, "uma": 1, "two": 2, "dois": 2, "duas": 2, "three": 3, "tres": 3}

_WEEKDAYS: dict[str, int] = {}
for _i, _names in enumerate(
    (
        ("monday", "mon", "segunda", "segunda-feira", "seg"),
        ("tuesday", "tue", "terca", "terca-feira", "ter"),
        ("wednesday", "wed", "quarta", "quarta-feira", "qua"),
        ("thursday", "thu", "quinta", "quinta-feira", "qui"),
        ("friday", "fri", "sexta", "sexta-feira", "sex"),
        ("saturday", "sat", "sabado", "sab"),
        ("sunday", "sun", "domingo", "dom"),
    )
):
    for _n in _names:
        _WEEKDAYS[_n] = _i

_WEEKDAY_PHRASE = re.compile(
    r"^(?:(?:on|next|na|no|nesta|neste|proxima|proximo)\s+)?"
    r"([a-z-]+)(?:\s+que vem)?\b\s*(.*)$"
)
_RELATIVE_PREFIX = re.compile(r"^(?:in|em|daqui a|daqui|dentro de|within|after|depois de)\s+")
_DURATION_PART = re.compile(r"(?:(\d+(?:[.,]\d+)?)\s*|(an|a|one|uma|um|two|dois|duas|three|tres)\s+)([a-z]+)")
_CLOCK = re.compile(
    r"^(?:(?:at|as|a|@)\s+)?(?P<h>\d{1,2})(?:(?::|h)(?P<m>\d{2}))?\s*"
    r"(?P<suffix>h|am|pm|horas?|da manha|da tarde|da noite|in the morning|in the evening)?$"
)
_NAMED_CLOCK = {
    "meio-dia": time(12, 0),
    "meio dia": time(12, 0),
    "noon": time(12, 0),
    "midday": time(12, 0),
    "meia-noite": time(0, 0),
    "meia noite": time(0, 0),
    "midnight": time(0, 0),
}


def _fold(text: str) -> str:
    """Lowercase, no accents, single spaces ("Às 15h" -> "as 15h")."""
    plain = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return " ".join(plain.lower().split())


def parse_duration(text: str) -> float | None:
    """'20m', '20 minutos', '1h30m', '1 hora e 30 minutos', 'meia hora' -> seconds; None if not a duration."""
    s = _fold(text)
    if s in ("meia hora", "half an hour", "half hour"):
        return 1800.0
    rest = re.sub(r"\b(e|and)\b|,", " ", s)
    total, pos = 0.0, 0
    rest = rest.strip()
    while pos < len(rest):
        m = _DURATION_PART.match(rest, pos)
        if not m or m.group(3) not in _UNIT_SECONDS:
            return None
        amount = float(m.group(1).replace(",", ".")) if m.group(1) else float(_NUMBER_WORDS[m.group(2)])
        total += amount * _UNIT_SECONDS[m.group(3)]
        pos = m.end()
        while pos < len(rest) and rest[pos] == " ":
            pos += 1
    return total if total > 0 else None


def _parse_clock(text: str) -> time | None:
    s = text.strip()
    if s in _NAMED_CLOCK:
        return _NAMED_CLOCK[s]
    m = _CLOCK.match(s)
    if not m:
        return None
    hour, minute, suffix = int(m.group("h")), int(m.group("m") or 0), m.group("suffix") or ""
    has_prefix = s[0].isalpha() or s.startswith("@")
    if not (suffix or m.group("m") or has_prefix):
        return None  # a bare number is not a time
    if suffix in ("pm", "da tarde", "da noite", "in the evening") and hour < 12:
        hour += 12
    elif suffix == "am" and hour == 12:
        hour = 0
    if hour > 23 or minute > 59:
        return None
    return time(hour, minute)


def _split_day(s: str, today: date) -> tuple[date | None, int | None, str]:
    """Strip a day word from the front or the end. Returns (date, weekday, rest)."""
    words = {
        "depois de amanha": 2,
        "day after tomorrow": 2,
        "amanha": 1,
        "tomorrow": 1,
        "hoje": 0,
        "today": 0,
    }
    for word, days in words.items():
        for pattern in (rf"^{word}\b\s*", rf"\s*\b{word}$"):
            if re.search(pattern, s):
                return today + timedelta(days=days), None, re.sub(pattern, "", s, count=1).strip(" ,")
    m = _WEEKDAY_PHRASE.match(s)
    if m and m.group(1) in _WEEKDAYS:
        return None, _WEEKDAYS[m.group(1)], m.group(2).strip(" ,")
    return None, None, s


def parse_when(text: str, now: datetime) -> datetime:
    """The moment ``text`` names, as an aware datetime in ``now``'s zone. Always in the future."""
    tz = now.tzinfo
    assert tz is not None, "now must be timezone-aware"
    raw = text.strip()
    if not raw:
        raise ValueError("empty time")
    s = _fold(raw)
    if s in ("now", "agora", "ja"):
        return now + timedelta(seconds=1)
    # 1. ISO 8601 ("2026-12-28T15:00", "2026-12-28 15:00", with or without a zone).
    if re.match(r"^\d{4}-\d{2}-\d{2}", raw):
        try:
            moment = datetime.fromisoformat(raw)
        except ValueError as exc:
            raise ValueError(f"not a valid date: {raw!r}") from exc
        moment = moment.replace(tzinfo=tz) if moment.tzinfo is None else moment.astimezone(tz)
        return _not_past(moment, now)
    # 2. Relative ("in 20m", "em 20 minutos", "daqui a 1 hora", or a bare "20 minutos").
    prefixed = _RELATIVE_PREFIX.match(s)
    if prefixed:
        seconds = parse_duration(s[prefixed.end() :])
        if seconds is None:
            raise ValueError(f"not a duration: {raw!r}")
        return now + timedelta(seconds=seconds)
    clock_only = _parse_clock(s)
    if clock_only is None and not re.search(r"\d+\s*h\b", s):  # "2h" alone is 02:00, not "in 2 hours"
        seconds = parse_duration(s)
        if seconds is not None:
            return now + timedelta(seconds=seconds)
    # 3. Day word and/or clock time ("amanhã às 8h", "segunda 9:30", "às 15h", "3pm").
    today = now.date()
    day, weekday, rest = _split_day(s, today)
    clock = _parse_clock(rest) if rest else None
    if rest and clock is None:
        raise ValueError(f"not a time: {raw!r}")
    if day is None and weekday is None and clock is None:
        raise ValueError(f"not a time: {raw!r}")
    clock = clock or (DEFAULT_TIME if (day is not None and day != today) or weekday is not None else None)
    if clock is None:  # "hoje" alone
        raise ValueError(f"no time of day in {raw!r}")
    if weekday is not None:
        ahead = (weekday - today.weekday()) % 7
        candidate = _at(today + timedelta(days=ahead), clock, tz)
        return candidate if candidate > now else candidate + timedelta(days=7)
    if day is not None:
        return _not_past(_at(day, clock, tz), now)
    candidate = _at(today, clock, tz)
    return candidate if candidate > now else candidate + timedelta(days=1)


def _at(day: date, clock: time, tz: tzinfo) -> datetime:
    return datetime.combine(day, clock).replace(tzinfo=tz)


def _not_past(moment: datetime, now: datetime) -> datetime:
    if moment < now - timedelta(seconds=PAST_SLACK):
        raise ValueError(f"{moment:%Y-%m-%d %H:%M} already passed")
    return max(moment, now + timedelta(seconds=1))


# --------------------------------------------------------------------------- repeats

RepeatKind = Literal["daily", "weekdays", "weekly", "cron"]
_CRON_FIELD = re.compile(r"^[\d*/,\-a-z]+$")


@dataclass(frozen=True)
class Repeat:
    kind: RepeatKind
    cron: str = ""  # only for kind == "cron": "0 8 * * 1-5"

    @property
    def label(self) -> str:
        return self.cron if self.kind == "cron" else self.kind


def parse_repeat(text: str | None) -> Repeat | None:
    """None/"" -> no repeat. Raises ValueError for anything else it does not know."""
    if not text or not text.strip():
        return None
    s = _fold(text)
    if s in ("no", "none", "never", "once", "nao", "nunca", "uma vez", "off"):
        return None
    if s in ("daily", "every day", "everyday", "diario", "diariamente", "todo dia", "todos os dias"):
        return Repeat("daily")
    if s in (
        "weekdays",
        "every weekday",
        "workdays",
        "dias uteis",
        "todo dia util",
        "de segunda a sexta",
        "monday to friday",
        "mon-fri",
    ):
        return Repeat("weekdays")
    if s in ("weekly", "every week", "semanal", "semanalmente", "toda semana", "todas as semanas"):
        return Repeat("weekly")
    fields = s.split()
    if len(fields) == 5 and all(_CRON_FIELD.match(f) for f in fields):
        return Repeat("cron", " ".join(fields))
    raise ValueError(f"unknown repeat {text!r}")


# --------------------------------------------------------------------------- display


def iso_local(moment: datetime) -> str:
    """'2026-12-28T15:00' (seconds only when they are not zero). Local time, no zone."""
    return moment.strftime("%Y-%m-%dT%H:%M:%S" if moment.second else "%Y-%m-%dT%H:%M")


def clock_text(moment: datetime, language: str) -> str:
    """pt: '15h', '15h30'; en: '15:00'."""
    if language == "pt":
        return f"{moment.hour}h" + (f"{moment.minute:02d}" if moment.minute else "")
    return f"{moment:%H:%M}"


def human_time(moment: datetime, now: datetime, language: str) -> str:
    """'às 15h' / 'amanhã às 8h' / 'seg às 8h' / '30/12 às 8h' (en: 'at 15:00', 'tomorrow at 08:00')."""
    moment = moment.astimezone(now.tzinfo)
    clock = clock_text(moment, language)
    days = (moment.date() - now.date()).days
    if days == 0:
        return t("schedule.time.today", clock=clock)
    if days == 1:
        return t("schedule.time.tomorrow", clock=clock)
    if 1 < days < 7:
        names = t("schedule.time.weekdays").split(",")
        return t("schedule.time.weekday", day=names[moment.weekday()], clock=clock)
    if language == "pt":
        return t("schedule.time.date", day=f"{moment:%d/%m}", clock=clock)
    return t("schedule.time.date", day=f"{moment.day} {moment:%b}", clock=clock)
