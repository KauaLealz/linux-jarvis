from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from linux_jarvis import i18n
from linux_jarvis.schedule.store import crontab_weekdays, make_trigger
from linux_jarvis.schedule.when import Repeat, human_time, iso_local, parse_duration, parse_repeat, parse_when

TZ = ZoneInfo("America/Sao_Paulo")
NOW = datetime(2026, 12, 28, 14, 0, tzinfo=TZ)  # a Monday


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("in 20m", "2026-12-28T14:20"),
        ("em 20 minutos", "2026-12-28T14:20"),
        ("daqui a 1 hora", "2026-12-28T15:00"),
        ("in 1h30m", "2026-12-28T15:30"),
        ("em 1 hora e 30 minutos", "2026-12-28T15:30"),
        ("em meia hora", "2026-12-28T14:30"),
        ("in 5s", "2026-12-28T14:00:05"),
        ("20 minutos", "2026-12-28T14:20"),
        ("às 15h", "2026-12-28T15:00"),
        ("Às 15h30", "2026-12-28T15:30"),
        ("15:45", "2026-12-28T15:45"),
        ("at 3pm", "2026-12-28T15:00"),
        ("às 13h", "2026-12-29T13:00"),  # already passed today: tomorrow
        ("2h", "2026-12-29T02:00"),  # a bare "2h" is a time of day
        ("8 da noite", "2026-12-28T20:00"),
        ("meio-dia", "2026-12-29T12:00"),
        ("amanhã às 8h", "2026-12-29T08:00"),
        ("tomorrow at 8am", "2026-12-29T08:00"),
        ("amanhã", "2026-12-29T09:00"),
        ("segunda às 9h", "2027-01-04T09:00"),  # Monday 09:00 already passed
        ("sexta 18h", "2027-01-01T18:00"),
        ("on friday at 6pm", "2027-01-01T18:00"),
        ("2026-12-28T15:00", "2026-12-28T15:00"),
        ("2026-12-28 15:00", "2026-12-28T15:00"),
    ],
)
def test_parse_when(text: str, expected: str) -> None:
    assert iso_local(parse_when(text, NOW)) == expected


@pytest.mark.parametrize("text", ["", "banana", "20", "2026-12-27T15:00", "às 25h", "hoje", "in 3 bananas"])
def test_parse_when_rejects(text: str) -> None:
    with pytest.raises(ValueError):
        parse_when(text, NOW)


def test_parse_when_keeps_the_zone_and_converts_others() -> None:
    utc = parse_when("2026-12-28T18:00+00:00", NOW)
    assert utc.tzinfo == TZ and utc.hour == 15


def test_duration() -> None:
    assert parse_duration("1h 30min") == 5400
    assert parse_duration("an hour") == 3600
    assert parse_duration("soon") is None


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("daily", Repeat("daily")),
        ("todos os dias", Repeat("daily")),
        ("dias úteis", Repeat("weekdays")),
        ("weekly", Repeat("weekly")),
        ("0 8 * * 1-5", Repeat("cron", "0 8 * * 1-5")),
        ("", None),
        (None, None),
        ("once", None),
    ],
)
def test_parse_repeat(text: str | None, expected: Repeat | None) -> None:
    assert parse_repeat(text) == expected


def test_parse_repeat_rejects() -> None:
    with pytest.raises(ValueError):
        parse_repeat("every blue moon")


def test_crontab_weekdays_uses_sunday_zero() -> None:
    # APScheduler 3 reads 0 as Monday; crontab and the tool contract read 0 as Sunday.
    assert crontab_weekdays("1-5") == "mon,tue,wed,thu,fri"
    assert crontab_weekdays("0") == "sun"
    assert crontab_weekdays("7") == "sun"
    assert crontab_weekdays("0-6") == "*"
    assert crontab_weekdays("*/2") == "sun,tue,thu,sat"
    assert crontab_weekdays("mon-fri") == "mon-fri"


def test_cron_trigger_runs_monday_to_friday() -> None:
    trigger = make_trigger(NOW, Repeat("cron", "0 8 * * 1-5"), TZ)
    first = trigger.get_next_fire_time(None, NOW)
    assert first is not None and iso_local(first) == "2026-12-29T08:00"  # Tuesday
    saturday = datetime(2027, 1, 2, 9, 0, tzinfo=TZ)
    after = make_trigger(saturday, Repeat("cron", "0 8 * * 1-5"), TZ).get_next_fire_time(None, saturday)
    assert after is not None and iso_local(after) == "2027-01-04T08:00"  # Monday, not Sunday


def test_weekly_and_weekdays_triggers() -> None:
    friday = datetime(2027, 1, 1, 18, 0, tzinfo=TZ)
    weekly = make_trigger(friday, Repeat("weekly"), TZ)
    second = weekly.get_next_fire_time(friday, friday)
    assert second is not None and iso_local(second) == "2027-01-08T18:00"
    weekdays = make_trigger(friday, Repeat("weekdays"), TZ)
    nxt = weekdays.get_next_fire_time(friday, friday)
    assert nxt is not None and iso_local(nxt) == "2027-01-04T18:00"


def test_human_time() -> None:
    i18n.set_language("pt")
    assert human_time(datetime(2026, 12, 28, 15, 0, tzinfo=TZ), NOW, "pt") == "às 15h"
    assert human_time(datetime(2026, 12, 29, 8, 30, tzinfo=TZ), NOW, "pt") == "amanhã às 8h30"
    assert human_time(datetime(2026, 12, 31, 8, 0, tzinfo=TZ), NOW, "pt") == "qui às 8h"
    assert human_time(datetime(2027, 1, 20, 8, 0, tzinfo=TZ), NOW, "pt") == "em 20/01 às 8h"
    i18n.set_language("en")
    assert human_time(datetime(2026, 12, 28, 15, 0, tzinfo=TZ), NOW, "en") == "at 15:00"
    assert human_time(datetime(2026, 12, 29, 8, 0, tzinfo=TZ), NOW, "en") == "tomorrow at 08:00"
