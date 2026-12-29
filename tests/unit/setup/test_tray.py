"""The tray icon (I6): mode, mute, stop listening, stop looking, quit; orange while the
mouse and keyboard are in use (plan 1119)."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from types import SimpleNamespace
from typing import Any, cast

import pytest

from linux_jarvis.config import Config
from linux_jarvis.core.events import (
    EventBus,
    InputInUse,
    LookChanged,
    ModeChanged,
    MuteRequested,
    RequestDone,
    RequestStep,
    WatchIntervalChanged,
)
from linux_jarvis.paths import Paths
from linux_jarvis.subsystem import DaemonContext, Level
from linux_jarvis.tray import menu, service


def test_menu_has_the_five_controls() -> None:
    items = {i.key: i for i in menu.items(menu.TrayState(mode="balanced"))}
    assert items["mode_title"].label == "Mode: Balanced" and not items["mode_title"].enabled
    assert [items[f"mode_{m}"].active for m in menu.MODES] == [False, True, False]
    assert items["mode_auto"].command == ("mode", {"mode": "auto"})
    assert items["mute"].command == ("mute", {"on": True, "source": "tray"})
    assert items["listen"].enabled and items["listen"].command == ("listen", {"on": False})
    assert items["watch"].command == ("watch", {"interval": "off", "seconds": None})
    assert items["quit"].command == ("quit", {})
    muted = {i.key: i for i in menu.items(menu.TrayState(muted=True, watching=False))}
    assert muted["mute"].command == ("mute", {"on": False, "source": "tray"})
    assert not muted["watch"].enabled
    assert muted["listen"].enabled  # always: the tray cannot see every capture start, and off is harmless


def test_careful_mode_offers_no_stop_looking_and_a_look_shows() -> None:
    careful = {i.key: i for i in menu.items(menu.TrayState(mode="careful", watching=True))}
    assert not careful["watch"].enabled  # careful never looks (plan 346)
    assert "looking" not in careful
    looking = {i.key: i for i in menu.items(menu.TrayState(looking=True))}
    assert looking["looking"].label == "Looking at the screen now" and not looking["looking"].enabled
    assert menu.icon(menu.TrayState(looking=True)) == menu.ICON_LOOKING


def test_icon_is_orange_while_hands_are_in_use() -> None:
    assert menu.icon(menu.TrayState()) == menu.ICON_IDLE
    assert menu.icon(menu.TrayState(muted=True)) == menu.ICON_MUTED
    assert menu.icon(menu.TrayState(muted=True, hands=True)) == menu.ICON_HANDS
    svg = (menu.ICON_DIR / f"{menu.ICON_HANDS}.svg").read_text()
    assert "#f57900" in svg  # Tango orange


def test_state_file_round_trip(jpaths: Paths) -> None:
    path = menu.state_file(jpaths.runtime_dir)
    menu.write_state(path, menu.TrayState(mode="auto", hands=True))
    assert menu.read_state(path) == menu.TrayState(mode="auto", hands=True)
    assert path.stat().st_mode & 0o777 == 0o600
    path.write_text("{not json")
    assert menu.read_state(path) is None


@pytest.fixture
async def tray(jpaths: Paths) -> Any:
    bus = EventBus(asyncio.get_running_loop())
    jpaths.apps_file.write_text('mode = "careful"\n')
    ran: list[list[str]] = []

    def run(cmd: Sequence[str]) -> int:
        ran.append(list(cmd))
        return 0

    sub = service.TraySubsystem(available=lambda: True, run=run)
    ctx = SimpleNamespace(paths=jpaths, bus=bus, config=Config(jpaths.config_file, None))
    await sub.start(cast(DaemonContext, ctx))
    yield sub, bus, ran, menu.state_file(jpaths.runtime_dir)
    await sub.stop()


async def settle() -> None:
    for _ in range(3):
        await asyncio.sleep(0)


async def test_service_follows_the_bus_and_writes_the_state(tray: Any) -> None:
    sub, bus, ran, path = tray
    assert menu.read_state(path) == menu.TrayState(mode="careful", watching=True, language="en")
    launch = next(c for c in ran if c[0] == "systemd-run")
    assert launch[-2:] == ["-m", "linux_jarvis.tray.indicator"]
    assert any(c.startswith("--unit=jarvis-tray") for c in launch)
    bus.post(ModeChanged(mode="auto"))
    bus.post(MuteRequested(on=True))
    bus.post(LookChanged(looking=True))
    bus.post(WatchIntervalChanged(seconds=None))
    await settle()
    state = menu.read_state(path)
    assert state is not None
    assert (state.mode, state.muted, state.looking, state.watching) == ("auto", True, True, False)
    bus.post(LookChanged(looking=False))
    await settle()
    assert menu.read_state(path).looking is False  # type: ignore[union-attr]
    assert sub.status().level == Level.OK


async def test_hands_turn_orange_while_desktop_injects_input(tray: Any) -> None:
    sub, bus, _ran, path = tray
    bus.post(RequestStep(turn_id=1, ok=True, text="clicked", tool="act"))
    await settle()
    assert not sub.state.hands  # no guessing from steps: only desktop's InputInUse counts
    bus.post(InputInUse(active=True))
    await settle()
    assert menu.read_state(path).hands is True  # type: ignore[union-attr]
    bus.post(InputInUse(active=False))
    await settle()
    assert menu.read_state(path).hands is False  # type: ignore[union-attr]
    bus.post(InputInUse(active=True))
    await settle()
    bus.post(RequestDone(turn_id=2, state="done"))  # the request ended: never left orange
    await settle()
    assert menu.read_state(path).hands is False  # type: ignore[union-attr]


async def test_without_the_library_the_tray_says_why(jpaths: Paths) -> None:
    sub = service.TraySubsystem(available=lambda: False, run=lambda cmd: 0)
    ctx = SimpleNamespace(
        paths=jpaths, bus=EventBus(asyncio.get_running_loop()), config=Config(jpaths.config_file, None)
    )
    await sub.start(cast(DaemonContext, ctx))
    status = sub.status()
    assert status.level == Level.WARN and "gir1.2-ayatanaappindicator3-0.1" in status.summary
    await sub.stop()
