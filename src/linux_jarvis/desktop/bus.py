"""One session-bus connection for Window Calls and the portals (dbus-fast, core loop)."""

from __future__ import annotations

import asyncio
from typing import Any

from dbus_fast import Message, MessageType
from dbus_fast.aio import MessageBus

#: Plan 2008: 0.8 s per call into GNOME.
CALL_TIMEOUT = 0.8


class DBusError(Exception):
    def __init__(self, name: str, text: str) -> None:
        super().__init__(f"{name}: {text}")
        self.name = name


class SessionBus:
    def __init__(self) -> None:
        self._bus: MessageBus | None = None
        self._lock = asyncio.Lock()

    async def get(self) -> MessageBus:
        async with self._lock:
            if self._bus is None or not self._bus.connected:
                self._bus = await asyncio.wait_for(MessageBus().connect(), 3.0)
            return self._bus

    async def call(
        self,
        dest: str,
        path: str,
        iface: str,
        member: str,
        signature: str = "",
        body: list[Any] | None = None,
        *,
        timeout: float = CALL_TIMEOUT,
    ) -> list[Any]:
        bus = await self.get()
        msg = Message(destination=dest, path=path, interface=iface, member=member, signature=signature, body=body or [])
        reply = await asyncio.wait_for(bus.call(msg), timeout)
        if reply is None:
            return []
        if reply.message_type == MessageType.ERROR:
            raise DBusError(reply.error_name or "error", str(reply.body[0]) if reply.body else "")
        return list(reply.body)

    def close(self) -> None:
        if self._bus is not None and self._bus.connected:
            self._bus.disconnect()
        self._bus = None
