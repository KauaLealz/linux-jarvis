"""Ready-made Gmail and Google Calendar links, and the fields their confirmations show
(E1-E4, plan 678-704, 2013-2016, 3094-3096).

E-mail and calendar use the user's own account in the browser: no connector. Claude
opens the exact link instead of clicking through menus, and every send or save shows
the real data first: recipient, subject and text (E2), or date, time and guests (E4).

``account`` is Gmail's ``/u/N/`` index (0 = the first signed-in account).
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable, Mapping, Sequence
from urllib.parse import parse_qs, quote, urlencode, urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from linux_jarvis.i18n import register, t

GMAIL = "https://mail.google.com/mail/u/{account}/"
CALENDAR = "https://calendar.google.com/calendar/u/{account}/r"
CALENDAR_EVENT = "https://calendar.google.com/calendar/render"

GMAIL_HOSTS = frozenset({"mail.google.com"})
CALENDAR_HOSTS = frozenset({"calendar.google.com"})

register(
    "browser",
    {
        "en": {
            "browser.field.to": "To",
            "browser.field.cc": "Cc",
            "browser.field.bcc": "Bcc",
            "browser.field.subject": "Subject",
            "browser.field.text": "Text",
            "browser.field.event": "Event",
            "browser.field.date": "Date",
            "browser.field.time": "Time",
            "browser.field.guests": "Guests",
            "browser.field.where": "Where",
            "browser.field.none": "(none)",
            "browser.field.all_day": "all day",
            "browser.date_format": "%Y-%m-%d",
        },
        "pt": {
            "browser.field.to": "Para",
            "browser.field.cc": "Cc",
            "browser.field.bcc": "Cco",
            "browser.field.subject": "Assunto",
            "browser.field.text": "Texto",
            "browser.field.event": "Compromisso",
            "browser.field.date": "Data",
            "browser.field.time": "Hora",
            "browser.field.guests": "Convidados",
            "browser.field.where": "Onde",
            "browser.field.none": "(ninguém)",
            "browser.field.all_day": "o dia todo",
            "browser.date_format": "%d/%m/%Y",
        },
    },
)


def _gmail(account: int) -> str:
    return GMAIL.format(account=int(account))


def _q(text: str) -> str:
    return quote(text, safe="")


def _join(addresses: str | Iterable[str]) -> str:
    items = [addresses] if isinstance(addresses, str) else list(addresses)
    return ",".join(a.strip() for item in items for a in item.split(",") if a.strip())


# ---------------------------------------------------------------- Gmail (E1, E2)


def gmail_search(query: str, *, account: int = 0) -> str:
    """A Gmail search results page (``#search/<query>``)."""
    return f"{_gmail(account)}#search/{_q(query)}"


def gmail_unread(*, account: int = 0, inbox_only: bool = True) -> str:
    """E1: the unread messages (of the inbox, by default)."""
    return gmail_search("is:unread in:inbox" if inbox_only else "is:unread", account=account)


def gmail_message(message_id: str, *, account: int = 0) -> str:
    """One message: a Gmail thread id (``FMfcg...`` or hex) or an RFC 822 Message-ID."""
    mid = message_id.strip().strip("<>")
    if "@" in mid:  # the Message-ID header: found by search
        return gmail_search(f"rfc822msgid:{mid}", account=account)
    return f"{_gmail(account)}#all/{_q(mid)}"


def gmail_compose(
    to: str | Iterable[str] = "",
    subject: str = "",
    body: str = "",
    *,
    cc: str | Iterable[str] = "",
    bcc: str | Iterable[str] = "",
    account: int = 0,
) -> str:
    """E2: a new message with recipient, subject and text filled. Nothing is sent."""
    params = {"view": "cm", "fs": "1", "to": _join(to), "cc": _join(cc), "bcc": _join(bcc), "su": subject, "body": body}
    query = urlencode({k: v for k, v in params.items() if v or k in ("view", "fs")}, quote_via=quote)
    return f"{_gmail(account)}?{query}"


def email_fields(
    to: str | Iterable[str],
    subject: str,
    text: str,
    *,
    cc: str | Iterable[str] = "",
    bcc: str | Iterable[str] = "",
) -> dict[str, str]:
    """E2 confirmation: what the question shows before an e-mail goes (plan 686-687, 1101).
    The whole text is shown: a cut text would let a hidden part be sent unseen."""
    fields = {t("browser.field.to"): _join(to) or t("browser.field.none")}
    if cc_list := _join(cc):
        fields[t("browser.field.cc")] = cc_list
    if bcc_list := _join(bcc):
        fields[t("browser.field.bcc")] = bcc_list
    fields[t("browser.field.subject")] = subject.strip()
    fields[t("browser.field.text")] = text.strip()
    return fields


# ---------------------------------------------------------------- Calendar (E3, E4)


def calendar_view(day: dt.date, view: str = "day", *, account: int = 0) -> str:
    """E3: the day, week or month around ``day`` (``view``: day, week, month, agenda)."""
    if view not in ("day", "week", "month", "agenda"):
        raise ValueError(f"unknown calendar view {view!r}")
    return f"{CALENDAR.format(account=int(account))}/{view}/{day.year}/{day.month}/{day.day}"


def _stamp(value: dt.date | dt.datetime) -> str:
    if isinstance(value, dt.datetime):
        if value.tzinfo is not None:
            return value.astimezone(dt.UTC).strftime("%Y%m%dT%H%M%SZ")
        return value.strftime("%Y%m%dT%H%M%S")
    return value.strftime("%Y%m%d")


def calendar_event(
    title: str,
    start: dt.date | dt.datetime,
    end: dt.date | dt.datetime | None = None,
    *,
    guests: Sequence[str] = (),
    details: str = "",
    location: str = "",
    timezone: str = "",
    account: int = 0,
) -> str:
    """E4: the "new event" page with title, date/time and guests filled. Nothing is saved.

    A ``date`` makes an all-day event; a ``datetime`` without ``end`` lasts one hour.
    Naive datetimes are local time (``timezone``, e.g. "America/Sao_Paulo", or the
    calendar's own zone when empty).
    """
    if end is None:
        end = start + (dt.timedelta(hours=1) if isinstance(start, dt.datetime) else dt.timedelta(days=1))
    if isinstance(start, dt.datetime) != isinstance(end, dt.datetime) or end <= start:  # type: ignore[operator]
        raise ValueError("end must be after start, and both dates or both date-times")
    params = {
        "action": "TEMPLATE",
        "text": title,
        "dates": f"{_stamp(start)}/{_stamp(end)}",
        "details": details,
        "location": location,
        "add": ",".join(g.strip() for g in guests if g.strip()),
        "ctz": timezone,
        "authuser": str(int(account)) if account else "",
    }
    return f"{CALENDAR_EVENT}?{urlencode({k: v for k, v in params.items() if v}, quote_via=quote)}"


def event_fields(
    title: str,
    start: dt.date | dt.datetime,
    end: dt.date | dt.datetime | None = None,
    *,
    guests: Sequence[str] = (),
    location: str = "",
) -> dict[str, str]:
    """E4 confirmation: date, time and guests before the event is saved (plan 692-693)."""
    fields = {t("browser.field.event"): title.strip(), t("browser.field.date"): _date_text(start, end)}
    fields[t("browser.field.time")] = _time_text(start, end)
    fields[t("browser.field.guests")] = ", ".join(g.strip() for g in guests if g.strip()) or t("browser.field.none")
    if location.strip():
        fields[t("browser.field.where")] = location.strip()
    return fields


def _date_text(start: dt.date | dt.datetime, end: dt.date | dt.datetime | None) -> str:
    fmt = t("browser.date_format")
    first = start.date() if isinstance(start, dt.datetime) else start
    text = first.strftime(fmt)
    if end is not None:
        last = end.date() if isinstance(end, dt.datetime) else end - dt.timedelta(days=1)
        if last > first:
            text += " - " + last.strftime(fmt)
    return text


def _time_text(start: dt.date | dt.datetime, end: dt.date | dt.datetime | None) -> str:
    if not isinstance(start, dt.datetime):
        return t("browser.field.all_day")
    stop = end if isinstance(end, dt.datetime) else start + dt.timedelta(hours=1)
    zone = f" {start.tzname()}" if start.tzinfo is not None and start.tzname() else ""
    return f"{start:%H:%M}-{stop:%H:%M}{zone}"


# ---------------------------------------------------------------- from a link back to fields


def _first(params: Mapping[str, list[str]], key: str) -> str:
    values = params.get(key) or [""]
    return values[0]


def _all(params: Mapping[str, list[str]], key: str, sep: str = ",") -> str:
    """Every value of a repeated parameter: the question must not hide a second ``bcc``."""
    return sep.join(v for v in params.get(key, []) if v.strip())


def _parse_stamp(text: str, zone: dt.tzinfo | None) -> dt.date | dt.datetime:
    """A ``dates`` stamp. UTC ("...Z") is shown in the link's zone (``ctz``) or the
    system's, so the confirmation shows the day and hour the user means."""
    if "T" in text:
        value = dt.datetime.strptime(text.rstrip("Z"), "%Y%m%dT%H%M%S")
        return value.replace(tzinfo=dt.UTC).astimezone(zone) if text.endswith("Z") else value
    return dt.datetime.strptime(text, "%Y%m%d").date()


def _zone(name: str) -> dt.tzinfo | None:
    try:
        return ZoneInfo(name) if name else None
    except (ZoneInfoNotFoundError, ValueError):
        return None  # unknown zone: the system's


def fields_from_link(url: str) -> dict[str, str] | None:
    """Confirmation fields from a compose or new-event link (what ``open`` is about to
    show), so the question shows the real data. None for other links."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    params = parse_qs(parts.query, keep_blank_values=True)
    if host in GMAIL_HOSTS and _first(params, "view") == "cm":
        return email_fields(
            _all(params, "to"),
            _all(params, "su", " | "),
            _all(params, "body", "\n\n"),
            cc=_all(params, "cc"),
            bcc=_all(params, "bcc"),
        )
    if host in CALENDAR_HOSTS and (_first(params, "action") == "TEMPLATE" or parts.path.endswith("/eventedit")):
        dates = _first(params, "dates")
        if "/" not in dates:
            return None
        try:
            zone = _zone(_first(params, "ctz"))
            start, end = (_parse_stamp(d, zone) for d in dates.split("/", 1))
        except ValueError:
            return None
        guests = [g for g in _all(params, "add").split(",") if g.strip()]
        return event_fields(
            _all(params, "text", " | "), start, end, guests=guests, location=_all(params, "location", " | ")
        )
    return None
