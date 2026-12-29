"""Notifications of the Claude Code hooks (D2): the final message, and a permission
request with the exact command and the Allow and Deny buttons (plan 2075-2077).

shortcut: the shell owns this small notifier because no shared "notify with buttons"
service exists yet (the notification AskChannel belongs to voice/setup). Move to that
service once it lands (docs/dev/requests/foundation.md).
"""

from __future__ import annotations

import asyncio
import contextlib
import html
import logging
from collections.abc import Sequence
from typing import Any, Protocol

from linux_jarvis import brand

log = logging.getLogger(__name__)


class Notifier(Protocol):
    async def notify(self, title: str, body: str) -> None:
        """Show a notification. Never raises."""
        ...

    async def choose(self, title: str, body: str, options: Sequence[str], *, timeout: float) -> str | None:
        """Show buttons; return the pressed one, None on dismiss, timeout or failure."""
        ...


class DesktopNotifications:
    """desktop-notifier on the session bus (GNOME's notification server)."""

    def __init__(self) -> None:
        self._notifier: Any = None

    def _get(self) -> Any:
        if self._notifier is None:
            from desktop_notifier import DesktopNotifier

            self._notifier = DesktopNotifier(app_name=brand.NAME)
        return self._notifier

    async def notify(self, title: str, body: str) -> None:
        try:
            await self._get().send(title=title, message=html.escape(body, quote=False))
        except Exception:
            log.warning("notification failed", exc_info=True)

    async def choose(self, title: str, body: str, options: Sequence[str], *, timeout: float) -> str | None:
        from desktop_notifier import Button, Urgency

        loop = asyncio.get_running_loop()
        answer: asyncio.Future[str | None] = loop.create_future()

        def done(value: str | None) -> None:
            if not answer.done():
                answer.set_result(value)

        buttons = [Button(title=o, on_pressed=lambda o=o: done(o)) for o in options]
        try:
            nid = await self._get().send(
                title=title,
                message=html.escape(body, quote=False),
                urgency=Urgency.Critical,
                buttons=buttons,
                on_dismissed=lambda: done(None),
                timeout=-1,
            )
        except Exception:
            log.warning("notification with buttons failed", exc_info=True)
            return None
        try:
            return await asyncio.wait_for(answer, timeout)
        except TimeoutError:
            return None
        finally:
            if not answer.done() or answer.cancelled() or answer.result() is None:
                # Timed out or the hook went away: the question must not stay on screen.
                with contextlib.suppress(Exception):
                    await asyncio.shield(self._get().clear(nid))
