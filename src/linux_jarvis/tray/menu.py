"""What the tray icon shows and what each item sends (I6; plan 339, 570, 1119-1120).

Pure data, no GTK: the indicator process (``indicator.py``) turns ``items(state)`` into a
``Gtk.Menu`` and sends ``item.command`` over the socket like any client, so tightening is
immediate and loosening still waits for the click on policy's notification.

State travels from the daemon to the indicator process in ``$XDG_RUNTIME_DIR/jarvis-tray.json``
(written atomically by ``tray/service.py``). Owner: setup (K19).
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from linux_jarvis import brand, i18n
from linux_jarvis.i18n import t

MODES = ("careful", "balanced", "auto")

i18n.register(
    "tray",
    {
        "en": {
            "tray.mode": "Mode: {mode}",
            "tray.mute": "Close the microphone",
            "tray.unmute": "Open the microphone",
            "tray.stop_listening": "Stop listening",
            "tray.stop_watching": "Stop looking at the screen",
            "tray.hands": "Using mouse and keyboard now",
            "tray.looking": "Looking at the screen now",
            "tray.quit": "Turn {name} off",
            "tray.failed": "{name}: {what} {fix}",
        },
        "pt": {
            "tray.mode": "Modo: {mode}",
            "tray.mute": "Fechar o microfone",
            "tray.unmute": "Abrir o microfone",
            "tray.stop_listening": "Parar de ouvir",
            "tray.stop_watching": "Parar de olhar a tela",
            "tray.hands": "Usando mouse e teclado agora",
            "tray.looking": "Olhando a tela agora",
            "tray.quit": "Desligar o {name}",
            "tray.failed": "{name}: {what} {fix}",
        },
    },
)

#: Stock icon names (Adwaita/Yaru) and the orange one shipped in ``tray/icons``.
ICON_IDLE = "audio-input-microphone-symbolic"
ICON_MUTED = "microphone-sensitivity-muted-symbolic"
ICON_HANDS = "hands-active"  # orange: mouse and keyboard in use (plan 1119)
ICON_LOOKING = "view-reveal-symbolic"  # an eye: the watcher is looking right now (A5, plan 829)
ICON_DIR = Path(__file__).with_name("icons")


@dataclass
class TrayState:
    mode: str = "balanced"
    muted: bool = False
    watching: bool = True  # the watcher's interval is not "off"
    looking: bool = False  # a proactive look is in flight
    hands: bool = False  # Jarvis is using the mouse and keyboard right now
    language: str = "en"


@dataclass(frozen=True)
class Item:
    key: str
    label: str
    command: tuple[str, dict[str, Any]] | None = None  # (socket command, args)
    enabled: bool = True
    radio: bool = False
    active: bool = False
    separator_before: bool = False


def items(state: TrayState) -> list[Item]:
    out = [Item("mode_title", t("tray.mode", mode=t(f"mode.{state.mode}")), enabled=False)]
    out += [Item(f"mode_{m}", t(f"mode.{m}"), ("mode", {"mode": m}), radio=True, active=state.mode == m) for m in MODES]
    if state.muted:
        out.append(Item("mute", t("tray.unmute"), ("mute", {"on": False, "source": "tray"}), separator_before=True))
    else:
        out.append(Item("mute", t("tray.mute"), ("mute", {"on": True, "source": "tray"}), separator_before=True))
    # Always enabled: "listen off" with nothing running is harmless, and the tray cannot see
    # every capture start (jarvis listen, an accepted offer), so a state-driven item lied.
    out.append(Item("listen", t("tray.stop_listening"), ("listen", {"on": False})))
    # Careful mode never looks (plan 346), so there is nothing to stop there.
    out.append(Item("watch", t("tray.stop_watching"), ("watch", {"interval": "off", "seconds": None}),
                    enabled=state.watching and state.mode != "careful"))  # fmt: skip
    if state.looking:
        out.append(Item("looking", t("tray.looking"), enabled=False, separator_before=True))
    if state.hands:
        out.append(Item("hands", t("tray.hands"), enabled=False, separator_before=True))
    out.append(Item("quit", t("tray.quit"), ("quit", {}), separator_before=True))
    return out


def icon(state: TrayState) -> str:
    if state.hands:
        return ICON_HANDS
    if state.looking:
        return ICON_LOOKING
    return ICON_MUTED if state.muted else ICON_IDLE


def state_file(runtime_dir: Path) -> Path:
    return runtime_dir / f"{brand.SLUG}-tray.json"


def write_state(path: Path, state: TrayState) -> None:
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(asdict(state), fh)
    tmp.replace(path)


def read_state(path: Path) -> TrayState | None:
    try:
        raw = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    known = {k: v for k, v in raw.items() if k in TrayState.__dataclass_fields__}
    return TrayState(**known)
