"""The tray subsystem (I6; K19): keeps the icon's state and runs the indicator process.

The daemon side follows the bus (mode, mute, watching, a look in flight, mouse and keyboard
in use) and writes ``$XDG_RUNTIME_DIR/jarvis-tray.json``; ``tray/indicator.py`` shows it. The
indicator is started with ``systemd-run --user`` as its own transient unit, so it is not a
descendant of the daemon: its clicks count as the user's (plan 1904-1909).
Owner: setup (K19).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import subprocess
import sys
import tomllib
from collections.abc import Callable, Sequence
from typing import Any

from linux_jarvis import brand, i18n
from linux_jarvis.core.events import (
    InputInUse,
    LookChanged,
    ModeChanged,
    MuteRequested,
    RequestDone,
    StopRequested,
    WatchIntervalChanged,
)
from linux_jarvis.subsystem import DaemonContext, Level, Subsystem, SubsystemStatus
from linux_jarvis.tray import menu

log = logging.getLogger(__name__)

ENV_PASS = ("WAYLAND_DISPLAY", "DISPLAY", "DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR", "LANG", "LC_ALL",
            "LC_MESSAGES", "XDG_CURRENT_DESKTOP", brand.env("HOME"))  # fmt: skip

i18n.register(
    "tray.service",
    {
        "en": {"tray.no_library": "tray icon off: gir1.2-ayatanaappindicator3-0.1 is missing"},
        "pt": {"tray.no_library": "ícone na barra desligado: falta o gir1.2-ayatanaappindicator3-0.1"},
    },
)


def library_available() -> bool:
    try:
        import gi  # type: ignore[import-not-found]

        gi.require_version("AyatanaAppIndicator3", "0.1")
    except (ImportError, ValueError):
        return False
    return True


def _run(cmd: Sequence[str]) -> int:
    try:
        return subprocess.run(list(cmd), capture_output=True, timeout=10, check=False).returncode
    except (OSError, subprocess.SubprocessError):
        return 1


class TraySubsystem(Subsystem):
    name = "tray"

    def __init__(
        self,
        *,
        available: Callable[[], bool] = library_available,
        run: Callable[[Sequence[str]], int] = _run,
    ) -> None:
        self.ctx: DaemonContext | None = None
        self.state = menu.TrayState()
        self._available = available
        self._run = run
        self.unit = ""
        self.running = False
        self.has_library = False
        self._unsubscribe: list[Callable[[], None]] = []

    # ----------------------------------------------------------------- lifecycle

    async def start(self, ctx: DaemonContext) -> None:
        self.ctx = ctx
        self.state = self.initial_state()
        self.write()
        bus = ctx.bus
        self._unsubscribe = [
            bus.subscribe(ModeChanged, self.on_mode),
            bus.subscribe(MuteRequested, self.on_mute),
            bus.subscribe(WatchIntervalChanged, self.on_watch),
            bus.subscribe(LookChanged, self.on_look),
            bus.subscribe(InputInUse, self.on_input),
            bus.subscribe((RequestDone, StopRequested), self.on_hands_off),
        ]
        self.has_library = self._available()
        if self.has_library:
            await asyncio.to_thread(self.launch)

    async def stop(self) -> None:
        for unsubscribe in self._unsubscribe:
            unsubscribe()
        if self.unit:
            await asyncio.to_thread(self._run, ["systemctl", "--user", "stop", self.unit])
        self.running = False
        assert self.ctx is not None
        with contextlib.suppress(OSError):
            menu.state_file(self.ctx.paths.runtime_dir).unlink()

    def initial_state(self) -> menu.TrayState:
        assert self.ctx is not None
        mode = "balanced"
        with contextlib.suppress(OSError, tomllib.TOMLDecodeError):
            mode = str(tomllib.loads(self.ctx.paths.apps_file.read_text()).get("mode", mode))
        watching = str(self.ctx.config.get("watch.interval")) != "off"
        return menu.TrayState(mode=mode if mode in menu.MODES else "balanced", watching=watching,
                              language=i18n.language())  # fmt: skip

    def launch(self) -> None:
        """Start the indicator as its own transient user unit (not a child of the daemon)."""
        assert self.ctx is not None
        manual = bool(os.environ.get(brand.env("HOME")))
        self.unit = f"{brand.SLUG}-tray-{os.getpid()}.service" if manual else f"{brand.SLUG}-tray.service"
        self._run(["systemctl", "--user", "stop", self.unit])
        self._run(["systemctl", "--user", "reset-failed", self.unit])
        cmd = ["systemd-run", "--user", "--quiet", "--collect", f"--unit={self.unit}",
               f"--description={brand.NAME} tray icon"]  # fmt: skip
        if not manual:  # the icon goes away with the service, even after a crash
            cmd += [f"--property=BindsTo={brand.SERVICE_UNIT}", f"--property=After={brand.SERVICE_UNIT}"]
        cmd += [f"--setenv={k}={os.environ[k]}" for k in ENV_PASS if os.environ.get(k)]
        cmd += [sys.executable, "-m", "linux_jarvis.tray.indicator"]
        self.running = self._run(cmd) == 0
        if not self.running:
            log.warning("could not start the tray icon (%s)", self.unit)

    def write(self) -> None:
        assert self.ctx is not None
        try:
            menu.write_state(menu.state_file(self.ctx.paths.runtime_dir), self.state)
        except OSError:
            log.exception("cannot write the tray state")

    def _set(self, **changes: Any) -> None:
        for key, value in changes.items():
            setattr(self.state, key, value)
        self.write()

    # ----------------------------------------------------------------- events

    def on_mode(self, ev: ModeChanged) -> None:
        if ev.mode in menu.MODES:
            self._set(mode=ev.mode)

    def on_mute(self, ev: MuteRequested) -> None:
        self._set(muted=ev.on)

    def on_watch(self, ev: WatchIntervalChanged) -> None:
        self._set(watching=ev.seconds is not None)

    def on_look(self, ev: LookChanged) -> None:
        self._set(looking=ev.looking)

    def on_input(self, ev: InputInUse) -> None:
        if self.state.hands != ev.active:
            self._set(hands=ev.active)

    def on_hands_off(self, ev: Any) -> None:
        # A request that ends (or a stop) never leaves the icon orange, even if desktop
        # did not get to post InputInUse(active=False).
        if self.state.hands:
            self._set(hands=False)

    # ----------------------------------------------------------------- health

    def status(self) -> SubsystemStatus:
        if not self.has_library:
            return SubsystemStatus(Level.WARN, i18n.t("tray.no_library"))
        return SubsystemStatus(Level.OK if self.running else Level.WARN)


def create() -> Subsystem:
    return TraySubsystem()
