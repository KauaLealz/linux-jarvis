"""The desktop subsystem: registers the "desktop" backend, runs the window watcher and
listens to accessibility events (typing, alerts) for watch."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import socket
from collections.abc import Coroutine
from typing import Any

from linux_jarvis import errors
from linux_jarvis.desktop import atspi, launch, strings  # noqa: F401 - strings registers i18n
from linux_jarvis.desktop.apps import AppStore
from linux_jarvis.desktop.backend import DesktopImpl
from linux_jarvis.desktop.bus import SessionBus
from linux_jarvis.desktop.portal import RemoteDesktop, Screenshot
from linux_jarvis.desktop.windows import NotificationAsker, Watcher, Windows
from linux_jarvis.i18n import t
from linux_jarvis.subsystem import DaemonContext, DoctorCheck, Level, Subsystem, SubsystemStatus

log = logging.getLogger(__name__)


async def a11y_bus_reachable(bus: SessionBus) -> bool:
    """The accessibility bus answers: its address is known and its socket accepts us."""
    try:
        (address,) = await bus.call("org.a11y.Bus", "/org/a11y/bus", "org.a11y.Bus", "GetAddress", timeout=3.0)
    except Exception as exc:
        log.warning("accessibility bus unknown: %s", exc)
        return False
    for part in str(address).split(";"):
        kind, _, rest = part.partition(":")
        params = dict(p.split("=", 1) for p in rest.split(",") if "=" in p)
        target = params.get("path") or ("\0" + params["abstract"] if "abstract" in params else "")
        if kind != "unix" or not target:
            continue
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(1.0)
        try:
            sock.connect(target)
            return True
        except OSError as exc:
            log.warning("accessibility bus %s unreachable: %s", target, exc)
        finally:
            sock.close()
    return False


class DesktopService(Subsystem):
    name = "desktop"

    def __init__(self) -> None:
        self.ctx: DaemonContext | None = None
        self.bus = SessionBus()
        self.impl: DesktopImpl | None = None
        self.watcher: Watcher | None = None
        self._task: asyncio.Task[None] | None = None
        self.tap: atspi.EventTap | None = None
        self._alerts: set[asyncio.Task[None]] = set()
        self._tree_ok = True

    async def start(self, ctx: DaemonContext) -> None:
        self.ctx = ctx
        if not atspi.available():
            raise errors.JarvisError("Atspi is not installed", "Install gir1.2-atspi-2.0 and restart.")
        # libatspi aborts the whole process (dbind-ERROR) when its bus is unreachable.
        if not await a11y_bus_reachable(self.bus):
            raise errors.JarvisError(t("desktop.doctor.tree.off"), t("desktop.doctor.tree.fix"), code="no_a11y_bus")
        await ctx.glib.run(atspi.init, timeout=3.0)
        store = AppStore(ctx.paths.apps_file, lambda: ctx.policy)
        windows = Windows(ctx.glib, self.bus, store=store)
        self.impl = impl = DesktopImpl(
            glib=ctx.glib,
            backends=ctx.backends,
            windows=windows,
            store=store,
            outputs_dir=ctx.paths.outputs_dir,
            portal=RemoteDesktop(self.bus),
            screenshot=Screenshot(self.bus),
            bus=ctx.bus,
        )
        ctx.backends.register("desktop", impl)
        self.watcher = watcher = Watcher(
            windows,
            store,
            ctx.bus,
            NotificationAsker(),
            site=impl.site_of,
            redact=lambda text: ctx.backends.secrets.redact(text),
        )
        self._task = asyncio.create_task(watcher.run(), name="desktop-watcher")
        loop = asyncio.get_running_loop()

        def alert(seen: atspi.AlertSeen) -> None:  # GLib thread -> core loop
            loop.call_soon_threadsafe(lambda: self._spawn(watcher.alert(seen)))

        self.tap = atspi.EventTap(impl.user_typed, alert)
        try:
            await ctx.glib.run(self.tap.start, timeout=3.0)
        except Exception as exc:  # typing and alerts are extras for watch: reading still works
            log.warning("accessibility events not available: %s", exc)
            self.tap = None

    def _spawn(self, coro: Coroutine[Any, Any, None]) -> None:
        task = asyncio.create_task(coro)
        self._alerts.add(task)
        task.add_done_callback(self._alerts.discard)

    async def stop(self) -> None:
        if self.tap is not None and self.ctx is not None:
            with contextlib.suppress(Exception):
                await self.ctx.glib.run(self.tap.stop, timeout=1.0)
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
        if self.watcher is not None:
            await self.watcher.stop()
        self.bus.close()

    def status(self) -> SubsystemStatus:
        if self.impl is None:
            return SubsystemStatus(Level.OFF)
        pending = self.impl.windows.pending
        if pending:
            return SubsystemStatus(
                Level.WARN, t("desktop.status.waiting", count=len(pending), apps=", ".join(pending.values()))
            )
        if not self._tree_ok:
            return SubsystemStatus(Level.WARN, t("desktop.status.no_tree"))
        return SubsystemStatus()

    async def doctor_check(self) -> list[DoctorCheck]:
        if self.ctx is None or self.impl is None:
            return []
        glib, impl = self.ctx.glib, self.impl
        checks: list[DoctorCheck] = []
        # Accessibility setting and Window Calls are checked by setup's doctor (fixable there).
        try:
            wins = await impl.windows.list()
            self._tree_ok = True
            checks.append(DoctorCheck(t("desktop.doctor.tree"), True, t("desktop.doctor.tree.ok", count=len(wins))))
        except Exception:
            self._tree_ok = False
            wins = []
            checks.append(
                DoctorCheck(t("desktop.doctor.tree"), False, t("desktop.doctor.tree.off"), t("desktop.doctor.tree.fix"))
            )
        portal = impl.portal is not None and await impl.portal.available()
        token = bool(portal and impl.portal is not None and await impl.portal.tokens.load())
        checks.append(
            DoctorCheck(
                t("desktop.doctor.portal"),
                portal,
                t("desktop.doctor.portal.ok", token=t("desktop.doctor.portal.token") if token else "")
                if portal
                else t("desktop.doctor.portal.off"),
                "" if portal else t("desktop.doctor.portal.fix"),
            )
        )
        asleep = []
        for w in wins:
            if w.frame is None or w.info.app not in launch.CHROMIUM_LIKE:
                continue
            walker = atspi.Walker(w.frame.ref, cap=5)
            with contextlib.suppress(Exception):
                await glib.run(walker.step, 0.5, timeout=1.5)
            if len(walker.elements) < 3:
                asleep.append(w.label)
        checks.append(
            DoctorCheck(
                t("desktop.doctor.chromium"),
                not asleep,
                t("desktop.doctor.chromium.off", apps=", ".join(sorted(set(asleep))))
                if asleep
                else t("desktop.doctor.chromium.ok"),
                t("desktop.doctor.chromium.fix") if asleep else "",
            )
        )
        return checks


def create() -> Subsystem:
    return DesktopService()
