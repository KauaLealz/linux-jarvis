"""Desktop notifications for reminders (desktop-notifier over D-Bus, on the core loop).

dbus-fast is asyncio-native, so no GLib thread is needed. A failure (no session bus,
no notification server) is logged and never breaks delivery: the reminder is still
spoken and posted on the bus. Owner: schedule (K09).
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Protocol

from linux_jarvis import brand

log = logging.getLogger(__name__)

SEND_TIMEOUT = 3.0


class Notifier(Protocol):
    async def notify(self, title: str, body: str) -> None: ...


class DesktopNotify:
    def __init__(self) -> None:
        self._n: Any = None  # created lazily; callbacks need the object alive

    async def notify(self, title: str, body: str) -> None:
        try:
            if self._n is None:
                from desktop_notifier import DesktopNotifier

                self._n = DesktopNotifier(app_name=brand.NAME)
            await asyncio.wait_for(self._n.send(title=title, message=body), SEND_TIMEOUT)
        except Exception as exc:  # no bus, no server, timeout: say it in the log, keep going
            log.warning("notification failed: %s", type(exc).__name__)
