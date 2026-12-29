"""Where the watcher's local signals come from (plan 2250-2270). All read-only.

* ``NotificationMonitor``: ``Notify`` calls on the session bus, seen with
  ``org.freedesktop.DBus.Monitoring.BecomeMonitor`` (eavesdrop; the connection never
  sends anything after that, as the monitor rules require);
* ``ScreenSaverWatch``: ``org.gnome.ScreenSaver`` ``GetActive`` and ``ActiveChanged``;
* ``TypingListener``: Atspi ``object:text-changed:insert`` on a focused editable
  element; only the moment is kept, never the text;
* ``DownloadWatcher``: the Downloads folder with watchfiles; a download is done when a
  temporary file (``.part``, ``.crdownload``...) turns into the final file.

Owner: watch (K22).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import threading
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from linux_jarvis import a11y

log = logging.getLogger(__name__)

RECONNECT_AFTER = 30.0


# --------------------------------------------------------------------------- notifications

NOTIFY_RULE = "type='method_call',interface='org.freedesktop.Notifications',member='Notify'"

OnNotify = Callable[[str, str, str], None]  # app (desktop id or app name), summary, body


def parse_notify(body: list[Any]) -> tuple[str, str, str] | None:
    """``Notify(s app_name, u id, s icon, s summary, s body, as actions, a{sv} hints, i timeout)``
    -> (app, summary, body). The app is the ``desktop-entry`` hint when present."""
    if len(body) < 7:
        return None
    app_name, _rid, _icon, summary, text, _actions, hints = body[:7]
    entry = hints.get("desktop-entry") if isinstance(hints, dict) else None
    app = str(getattr(entry, "value", entry) or app_name or "").strip()
    if app.endswith(".desktop"):
        app = app.removesuffix(".desktop")
    return app, str(summary or ""), str(text or "")


class NotificationMonitor:
    """Eavesdrops ``Notify`` calls. ``on_notify`` runs on the core loop."""

    def __init__(self, on_notify: OnNotify, *, ignore_apps: Iterable[str] = ()) -> None:
        self.on_notify = on_notify
        self.ignore = {a.lower() for a in ignore_apps}
        self.running = False
        self.error = ""
        self._task: asyncio.Task[None] | None = None
        self._bus: Any = None

    def start(self) -> None:
        self._task = asyncio.ensure_future(self._run())

    async def _run(self) -> None:
        from dbus_fast import BusType, Message, MessageType
        from dbus_fast.aio import MessageBus

        while True:
            try:
                bus = await MessageBus(bus_type=BusType.SESSION).connect()
                self._bus = bus
                reply = await bus.call(
                    Message(
                        destination="org.freedesktop.DBus",
                        path="/org/freedesktop/DBus",
                        interface="org.freedesktop.DBus.Monitoring",
                        member="BecomeMonitor",
                        signature="asu",
                        body=[[NOTIFY_RULE], 0],
                    )
                )
                if reply is None or reply.message_type == MessageType.ERROR:
                    raise RuntimeError(f"BecomeMonitor refused: {getattr(reply, 'body', None)}")
                bus.add_message_handler(self._on_message)
                self.running, self.error = True, ""
                log.info("watching notifications on the session bus")
                await bus.wait_for_disconnect()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.error = f"{type(exc).__name__}: {exc}"
                log.warning("notification monitor stopped: %s", self.error)
            self.running = False
            await asyncio.sleep(RECONNECT_AFTER)

    def _on_message(self, msg: Any) -> bool:
        # Always "handled": a monitor must never reply (the bus would drop us).
        try:
            if msg.member == "Notify" and msg.interface == "org.freedesktop.Notifications":
                parsed = parse_notify(list(msg.body))
                if parsed and parsed[0].lower() not in self.ignore:
                    self.on_notify(*parsed)
        except Exception:
            log.exception("could not read a notification")
        return True

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task
        if self._bus is not None:
            with contextlib.suppress(Exception):
                self._bus.disconnect()


# --------------------------------------------------------------------------- screen lock


class ScreenSaverWatch:
    """Is the screen locked? GNOME's ``org.gnome.ScreenSaver`` (read-only)."""

    NAME = "org.gnome.ScreenSaver"
    PATH = "/org/gnome/ScreenSaver"

    #: Seconds between tries while the screen saver does not answer (at login gnome-shell
    #: may not own the name yet). Everyone who needs the lock state waits for this watch.
    RETRY = (2.0, 5.0, 10.0, 30.0, 60.0)

    def __init__(self, on_locked: Callable[[bool], None]) -> None:
        self.on_locked = on_locked
        self.available = False
        self._bus: Any = None
        self._retry: asyncio.Task[None] | None = None

    async def start(self) -> None:
        """First try now; on failure keep trying in the background until ``stop``."""
        why = await self._connect()
        if why is not None:
            log.info("screen lock state not available yet (%s); trying again in the background", why)
            self._retry = asyncio.ensure_future(self._keep_trying())

    async def _keep_trying(self) -> None:
        tries = 0
        while True:
            await asyncio.sleep(self.RETRY[min(tries, len(self.RETRY) - 1)])
            tries += 1
            why = await self._connect()
            if why is None:
                log.info("screen lock state available after %d tries", tries + 1)
                return
            log.debug("screen lock state still not available: %s", why)  # off GNOME: every minute

    async def _connect(self) -> str | None:
        """None when connected, else why not."""
        from dbus_fast import BusType
        from dbus_fast.aio import MessageBus

        try:
            bus = await MessageBus(bus_type=BusType.SESSION).connect()
            self._bus = bus
            intro = await asyncio.wait_for(bus.introspect(self.NAME, self.PATH), 2.0)
            iface = bus.get_proxy_object(self.NAME, self.PATH, intro).get_interface(self.NAME)
            iface.on_active_changed(lambda active: self.on_locked(bool(active)))  # type: ignore[attr-defined]
            self.on_locked(bool(await iface.call_get_active()))  # type: ignore[attr-defined]
            self.available = True
            return None
        except Exception as exc:
            if self._bus is not None:
                with contextlib.suppress(Exception):
                    self._bus.disconnect()
                self._bus = None
            return f"{type(exc).__name__}: {exc}"

    async def stop(self) -> None:
        if self._retry is not None:
            self._retry.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._retry
        if self._bus is not None:
            with contextlib.suppress(Exception):
                self._bus.disconnect()


# --------------------------------------------------------------------------- typing


class TypingListener:
    """Remembers when the user last typed in a focused editable element (Atspi).

    Runs on the GLib thread; ``on_typed`` is called at most twice a second, from that
    thread (use a thread-safe callback such as ``bus.post``). The inserted text is
    never read. Started only when desktop is not running: desktop's ``EventTap`` is
    otherwise the daemon's one text-changed listener.
    """

    CHECK_GAP = 0.1  # a source is looked at once per gap at most
    STALL_PAUSE = 2.0  # after a call that timed out

    def __init__(self, on_typed: Callable[[], None]) -> None:
        self.on_typed = on_typed
        self.available = False
        self.error = ""
        self._listener: Any = None
        self._next = 0.0  # monotonic: no source is looked at before it
        self._lock = threading.Lock()

    def start_in_glib(self) -> None:
        if not a11y.reachable_sync():  # Atspi.init would abort the daemon (dbind-ERROR)
            self.error = "the accessibility bus is unreachable"
            log.info("typing detection not available: %s", self.error)
            return
        try:
            import gi  # type: ignore[import-not-found]

            gi.require_version("Atspi", "2.0")
            from gi.repository import Atspi  # type: ignore[import-not-found]

            Atspi.init()
            self._states = (Atspi.StateType.FOCUSED, Atspi.StateType.EDITABLE)
            self._listener = Atspi.EventListener.new(self._on_event)
            self._listener.register("object:text-changed:insert")
            self.available = True
        except Exception as exc:  # no Atspi on this machine or no a11y bus
            self.error = f"{type(exc).__name__}: {exc}"
            log.info("typing detection not available: %s", self.error)

    def _on_event(self, event: Any) -> None:
        now = time.monotonic()
        with self._lock:  # the gate comes before any call into the source (a D-Bus call)
            if now < self._next:
                return
            self._next = now + self.CHECK_GAP
        try:
            states = event.source.get_state_set()
            if not all(states.contains(s) for s in self._states):
                return
        except Exception as exc:
            if "timeout" in str(exc).lower() or "noreply" in str(exc).lower():
                with self._lock:
                    self._next = time.monotonic() + self.STALL_PAUSE
            return
        with self._lock:
            self._next = now + 0.5
        self.on_typed()

    def stop_in_glib(self) -> None:
        if self._listener is not None:
            with contextlib.suppress(Exception):
                self._listener.deregister("object:text-changed:insert")
            self._listener = None


# --------------------------------------------------------------------------- downloads

TEMP_SUFFIXES: tuple[str, ...] = (".part", ".crdownload", ".download", ".partial", ".opdownload", ".tmp")

_USER_DIR = re.compile(r'^\s*XDG_DOWNLOAD_DIR\s*=\s*"(.*)"\s*$', re.M)


def downloads_dir(env: dict[str, str] | None = None) -> Path:
    """XDG_DOWNLOAD_DIR from ``user-dirs.dirs``, else ~/Downloads."""
    env = dict(os.environ) if env is None else env
    home = Path(env.get("HOME") or Path.home())
    config = Path(env.get("XDG_CONFIG_HOME") or home / ".config")
    try:
        m = _USER_DIR.search((config / "user-dirs.dirs").read_text(encoding="utf-8"))
    except OSError:
        m = None
    if m:
        value = m.group(1).replace("$HOME", str(home))
        if value and value.rstrip("/") != str(home):
            return Path(value)
    return home / "Downloads"


def is_temp(name: str) -> bool:
    return name.lower().endswith(TEMP_SUFFIXES) or name.startswith(".")


def finished(changes: Iterable[tuple[int, str]], exists: Callable[[str], bool] = os.path.isfile) -> list[str]:
    """Downloads completed in one batch of watchfiles changes ((Change, path) pairs).

    A temporary file disappeared and a final file appeared (or was rewritten) in the
    same batch. Pairs by name (``a.zip.part`` -> ``a.zip``); a lone pair also counts
    (Chrome renames ``Unconfirmed 123.crdownload`` to the real name).
    """
    added, deleted = 1, 3  # watchfiles.Change.added / .deleted (modified = 2)
    changes = list(changes)
    gone = [p for c, p in changes if c == deleted and is_temp(os.path.basename(p))]
    if not gone:
        return []
    finals = sorted(
        {p for c, p in changes if c in (added, 2) and not is_temp(os.path.basename(p)) and exists(p)},
    )
    by_name = [f for f in finals if any(os.path.splitext(g)[0] == f for g in gone)]
    if by_name:
        return by_name
    return finals if len(finals) == 1 and len(gone) == 1 else []


class DownloadWatcher:
    """Posts ``on_done(path)`` when a download finishes in ``folder``."""

    def __init__(self, folder: Path, on_done: Callable[[str], None]) -> None:
        self.folder = folder
        self.on_done = on_done
        self.running = False
        self.error = ""
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._recent: dict[str, float] = {}

    def start(self) -> None:
        self._task = asyncio.ensure_future(self._run())

    async def _run(self) -> None:
        from watchfiles import awatch

        if not self.folder.is_dir():
            self.error = f"{self.folder} does not exist"
            log.info("downloads folder missing: %s", self.folder)
            return
        self.running = True
        try:
            async for changes in awatch(self.folder, stop_event=self._stop, recursive=False, debounce=800):
                now = time.monotonic()
                for path in finished((int(c), p) for c, p in changes):
                    if now - self._recent.get(path, -60.0) < 10.0:
                        continue  # the same file reported twice
                    self._recent[path] = now
                    self.on_done(path)
        except Exception as exc:
            self.error = f"{type(exc).__name__}: {exc}"
            log.warning("downloads watcher stopped: %s", self.error)
        finally:
            self.running = False

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            with contextlib.suppress(Exception, asyncio.CancelledError):
                await asyncio.wait_for(self._task, 3)
