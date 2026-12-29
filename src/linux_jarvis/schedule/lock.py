"""Is the screen locked? GNOME's ``org.gnome.ScreenSaver`` on the session bus (read-only).

Plan 1117-1118: with the screen locked, reminders show no details and requests wait for
the unlock. Schedule asks the screen saver itself instead of waiting for a
``ScreenLocked`` event, because it needs the state at boot and right after a resume,
when an overdue reminder is delivered at once:

* the state at start (``GetActive``);
* ``ActiveChanged`` while running. The signal only triggers a fresh ``GetActive``, so
  another client on the session bus cannot fake "unlocked" with a signal of that name;
* ``active()`` asks again just before each delivery.

Without the service (not GNOME, no session bus) ``active()`` returns None and schedule
falls back to ``ScreenLocked`` events. Owner: schedule (K09).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable
from typing import Any

log = logging.getLogger(__name__)

NAME = "org.gnome.ScreenSaver"
PATH = "/org/gnome/ScreenSaver"
IFACE = "org.gnome.ScreenSaver"
CONNECT_TIMEOUT = 3.0
ASK_TIMEOUT = 0.5  # GetActive before a delivery; gnome-shell answers in milliseconds


class ScreenLockWatch:
    def __init__(self, on_change: Callable[[bool], None]) -> None:
        self._on_change = on_change
        self._bus: Any = None
        self._tasks: set[asyncio.Task[None]] = set()
        self.available = False

    async def start(self) -> None:
        try:
            await asyncio.wait_for(self._connect(), CONNECT_TIMEOUT)
        except Exception as exc:
            log.info("screen lock state not available (%s); using ScreenLocked events", type(exc).__name__)
            return
        state = await self.active()
        if state is not None:
            self.available = True
            self._on_change(state)

    async def _connect(self) -> None:
        from dbus_fast import BusType, Message, MessageType
        from dbus_fast.aio import MessageBus

        bus = await MessageBus(bus_type=BusType.SESSION).connect()
        rule = f"type='signal',interface='{IFACE}',member='ActiveChanged'"
        reply = await bus.call(
            Message(
                destination="org.freedesktop.DBus",
                path="/org/freedesktop/DBus",
                interface="org.freedesktop.DBus",
                member="AddMatch",
                signature="s",
                body=[rule],
            )
        )
        if reply is None or reply.message_type == MessageType.ERROR:
            bus.disconnect()
            raise RuntimeError("AddMatch refused")

        def handler(msg: Any) -> None:
            if msg.message_type == MessageType.SIGNAL and msg.interface == IFACE and msg.member == "ActiveChanged":
                task = asyncio.ensure_future(self._refresh())
                self._tasks.add(task)
                task.add_done_callback(self._tasks.discard)

        bus.add_message_handler(handler)
        self._bus = bus

    async def _refresh(self) -> None:
        state = await self.active()
        if state is not None:
            self._on_change(state)

    async def active(self) -> bool | None:
        """True when locked, False when not, None when the screen saver cannot be asked."""
        if self._bus is None:
            return None
        from dbus_fast import Message, MessageType

        try:
            reply = await asyncio.wait_for(
                self._bus.call(Message(destination=NAME, path=PATH, interface=IFACE, member="GetActive")), ASK_TIMEOUT
            )
        except Exception as exc:
            log.info("GetActive failed: %s", type(exc).__name__)
            return None
        if reply is None or reply.message_type == MessageType.ERROR or not reply.body:
            return None
        return bool(reply.body[0])

    async def stop(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        if self._bus is not None:
            with contextlib.suppress(Exception):
                self._bus.disconnect()
            self._bus = None
        self.available = False
