"""Quiet hours (V8): inside ``voice.quiet_hours`` Jarvis answers only in writing."""

from __future__ import annotations

import datetime as dt


def parse(spec: str) -> tuple[dt.time, dt.time] | None:
    """'22:00-07:30' -> (22:00, 07:30); '' -> None (no quiet hours)."""
    if not spec or not spec.strip():
        return None
    start, end = spec.strip().split("-")
    return dt.time.fromisoformat(start), dt.time.fromisoformat(end)


def is_quiet(spec: str, now: dt.datetime | None = None) -> bool:
    window = parse(spec)
    if window is None:
        return False
    t = (now or dt.datetime.now()).time()
    start, end = window
    if start <= end:
        return start <= t < end
    return t >= start or t < end  # crosses midnight
