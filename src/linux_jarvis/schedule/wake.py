"""Notice when the PC comes back from suspend (plan 2662-2663).

asyncio timers run on the monotonic clock, which stops while the PC sleeps, so a
reminder due during the sleep would fire late by the whole sleep. Two sources call
``on_resume``:

* logind's ``PrepareForSleep(false)`` on the system bus (dbus-fast, asyncio);
* a 15 s tick that sees the wall clock jump ahead of the monotonic one (fallback when
  the system bus is missing, and for clock changes).

Only the signal counts as a resume for the rest of the daemon (``Resumed`` event); the
tick only re-arms the scheduler. Anyone on the system bus may emit a signal with this
name; the worst it can do is make the scheduler look at its jobs again.
Owner: schedule (K09).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Callable
from typing import Any

log = logging.getLogger(__name__)

LOGIND = "org.freedesktop.login1"
LOGIND_PATH = "/org/freedesktop/login1"
LOGIND_IFACE = "org.freedesktop.login1.Manager"
TICK = 15.0
JUMP = 5.0  # seconds the wall clock may run ahead of the monotonic clock in one tick
CONNECT_TIMEOUT = 3.0
_wall, _mono = time.time, time.monotonic  # module-level so tests can move the clocks


class SleepWatch:
    def __init__(self, on_resume: Callable[[bool], None]) -> None:
        """``on_resume(from_signal)``: True for logind's signal, False for a clock jump."""
        self._on_resume = on_resume
        self._bus: Any = None
        self._tick: asyncio.Task[None] | None = None
        self.listening = False  # logind signal subscribed

    async def start(self) -> None:
        self._tick = asyncio.ensure_future(self._clock_tick())
        try:
            await asyncio.wait_for(self._subscribe(), CONNECT_TIMEOUT)
            self.listening = True
        except Exception as exc:
            log.warning("no suspend signal from logind (%s); using the clock check only", type(exc).__name__)

    async def _subscribe(self) -> None:
        from dbus_fast import BusType, Message, MessageType
        from dbus_fast.aio import MessageBus

        bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
        rule = f"type='signal',interface='{LOGIND_IFACE}',member='PrepareForSleep',path='{LOGIND_PATH}'"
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
            if (
                msg.message_type == MessageType.SIGNAL
                and msg.member == "PrepareForSleep"
                and msg.interface == LOGIND_IFACE
                and msg.body
                and msg.body[0] is False
            ):
                log.info("resumed from suspend")
                self._on_resume(True)

        bus.add_message_handler(handler)
        self._bus = bus

    async def _clock_tick(self) -> None:
        wall, mono = _wall(), _mono()
        while True:
            await asyncio.sleep(TICK)
            now_wall, now_mono = _wall(), _mono()
            if (now_wall - wall) - (now_mono - mono) > JUMP:
                log.info("wall clock jumped ahead; re-arming the scheduler")
                self._on_resume(False)
            wall, mono = now_wall, now_mono

    async def stop(self) -> None:
        if self._tick is not None:
            self._tick.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._tick
        if self._bus is not None:
            self._bus.disconnect()
            self._bus = None
        self.listening = False
