"""``jarvis status`` and the one-line state shown by ``jarvis`` (plan 494-512, I3).

Input is the ``done.data`` of the daemon's ``status`` command::

    {"uptime": 11520.0, "pid": 4242, "version": "0.1.0",
     "rows": {"mode": {"text": "Balanced", "level": "ok"}, ...},     # subsystem.STATUS_ROWS
     "today": {"requests": 18, "offers": 4, "refused": 1},
     "subsystems": {"voice": {"state": "failed", "error": "..."}, ...}}

Color always comes with a symbol or a word; fits 80 columns.
Owner: foundation (K02).
"""

from __future__ import annotations

from typing import Any

from rich.console import Console
from rich.table import Table
from rich.text import Text

from linux_jarvis.i18n import t
from linux_jarvis.subsystem import STATUS_ROWS, TODAY_COUNTERS

WIDTH = 80
#: level -> (symbol, style). OK values carry no symbol: plain text is the default.
LEVELS: dict[str, tuple[str, str]] = {
    "ok": ("", ""),
    "warn": ("! ", "yellow"),
    "error": ("✗ ", "red"),
    "off": ("– ", "dim"),
}


def duration(seconds: float) -> str:
    seconds = int(seconds)
    h, rem = divmod(seconds, 3600)
    m = rem // 60
    if h:
        return t("duration.h_min", h=h, m=m)
    if m:
        return t("duration.min", m=m)
    return t("duration.s", s=seconds)


def _cell(value: dict[str, Any] | None) -> Text:
    if not value:
        symbol, style = LEVELS["off"]
        return Text(symbol + t("status.not_built"), style=style)
    symbol, style = LEVELS.get(str(value.get("level", "ok")), LEVELS["ok"])
    return Text(symbol + str(value.get("text", "")), style=style)


def render(data: dict[str, Any], console: Console | None = None) -> None:
    console = console or make_console()
    header = Text("● ", style="green")
    header.append(t("state.on_for", duration=duration(float(data.get("uptime", 0)))))
    console.print(header)
    console.print()
    table = Table.grid(padding=(0, 2))
    table.add_column(no_wrap=True)
    table.add_column(overflow="fold")
    rows: dict[str, Any] = data.get("rows") or {}
    for key in STATUS_ROWS:
        table.add_row(Text("  " + t(f"status.{key}")), _cell(rows.get(key)))
    problems = [
        f"{name}: {t('status.failed')}"
        for name, sub in sorted((data.get("subsystems") or {}).items())
        if sub.get("state") == "failed"
    ]
    if problems:
        symbol, style = LEVELS["error"]
        table.add_row(Text("  " + t("status.problems")), Text(symbol + "; ".join(problems), style=style))
    console.print(table)
    today = data.get("today") or {}
    if any(today.get(k) for k in TODAY_COUNTERS):
        console.print()
        console.print("  " + t("status.today_line", **{k: int(today.get(k, 0)) for k in TODAY_COUNTERS}))


def started_line(data: dict[str, Any]) -> Text:
    """ "● On. Mode Balanced, watching every 1 min." from the same status data."""
    rows = data.get("rows") or {}
    mode = (rows.get("mode") or {}).get("text")
    interval = data.get("watch_interval")
    if mode and interval:
        msg = t("state.started_line", mode=mode, interval=interval)
    elif mode:
        msg = t("state.started_line_nowatch", mode=mode)
    else:
        msg = t("state.started_line_min")
    line = Text("● ", style="green")
    line.append(msg)
    return line


def make_console() -> Console:
    console = Console(highlight=False, soft_wrap=False)
    console.width = min(console.width or WIDTH, WIDTH)
    return console
