from __future__ import annotations

from rich.console import Console

from linux_jarvis import i18n
from linux_jarvis.screens import status

DATA = {
    "uptime": 3 * 3600 + 12 * 60,
    "rows": {
        "mode": {"text": "Balanced", "level": "ok"},
        "microphone": {"text": "open, waiting for “Jarvis”", "level": "ok"},
        "watch": {"text": "every 1 min; last one 40 s ago", "level": "ok"},
        "listening": {"text": "nothing", "level": "off"},
        "claude": {"text": "Sonnet 5.6, ready; 29% of the plan used " + "x" * 80, "level": "warn"},
        "mcps": {"text": "✓ plane   ✓ outline", "level": "ok"},
        "reminders": {"text": "2; next at 3 pm", "level": "ok"},
    },
    "today": {"requests": 18, "offers": 4, "refused": 1},
    "subsystems": {"voice": {"state": "failed"}},
    "watch_interval": "1m",
}


def rendered(lang: str = "en") -> str:
    i18n.set_language(lang)
    console = Console(record=True, width=80, color_system="truecolor", force_terminal=True)
    status.render(DATA, console)
    return console.export_text()


def test_status_fits_80_columns_and_has_every_row() -> None:
    text = rendered()
    assert all(len(line) <= 80 for line in text.splitlines())
    for label in ("Mode", "Microphone", "Watch", "Listening", "Claude", "MCPs", "Reminders", "Waiting"):
        assert label in text
    assert "● On for 3 h 12 min" in text
    assert "Today: 18 requests, 4 offers, 1 refused" in text


def test_color_never_comes_alone() -> None:
    text = rendered()
    assert "! Sonnet" in text  # warn
    assert "– nothing" in text  # off
    assert "– not built yet" in text  # missing row (waiting)
    assert "✗ voice: failed to start" in text


def test_portuguese_labels() -> None:
    text = rendered("pt")
    assert "Ligado há 3 h 12 min" in text and "Microfone" in text and "Hoje: 18 pedidos" in text


def test_started_line() -> None:
    i18n.set_language("en")
    assert status.started_line(DATA).plain == "● On. Mode Balanced, watching every 1m."
    assert status.started_line({}).plain == "● On."
    assert status.duration(40) == "40 s" and status.duration(125) == "2 min"
