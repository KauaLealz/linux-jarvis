"""The browser backend (slot ``browser``): the address of a browser window's tab, read
from its address bar through Atspi on the GLib thread (plan 2013-2016)."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from linux_jarvis.desktop.api import WindowInfo
from linux_jarvis.integrations.browser.address import (
    AtspiNode,
    find_address,
    is_browser,
    is_chromium,
    is_gecko,
    is_private_window,
)

if TYPE_CHECKING:
    from linux_jarvis.core.events import GLibLoop

log = logging.getLogger(__name__)

#: The whole address search (find the frame, walk the browser's own bar). Each Atspi
#: call is held to 0.8 s by Atspi.set_timeout (desktop sets it, plan 2017).
READ_TIMEOUT = 2.0


def load_atspi() -> Any | None:
    try:
        import gi  # type: ignore[import-not-found]

        gi.require_version("Atspi", "2.0")
        from gi.repository import Atspi  # type: ignore[import-not-found]
    except (ImportError, ValueError):
        return None
    return Atspi


def _family(name: str) -> str:
    if is_chromium(name):
        return "chromium"
    return "gecko" if is_gecko(name) else name.lower()


def find_frame(atspi: Any, window: WindowInfo) -> Any | None:
    """The Atspi frame of ``window``: same process id (or, for Flatpak/Snap wrappers, the
    same browser family), then the same title; the active frame or the only one next."""
    desk = atspi.get_desktop(0)
    apps: list[Any] = []
    for i in range(desk.get_child_count()):
        app = desk.get_child_at_index(i)
        if app is None:
            continue
        try:
            pid, name = app.get_process_id(), app.get_name() or ""
        except Exception:  # noqa: S112 - a dead or busy element is skipped
            continue
        if window.pid and pid == window.pid:
            apps.insert(0, app)
        elif is_browser(name) and _family(name) == _family(window.app):
            apps.append(app)
    for app in apps:
        try:
            frames = [f for f in (app.get_child_at_index(k) for k in range(app.get_child_count())) if f is not None]
        except Exception:  # noqa: S112 - a dead or busy element is skipped
            continue
        for frame in frames:
            if (frame.get_name() or "") == window.title:
                return frame
        if window.focused:
            for frame in frames:
                if frame.get_state_set().contains(atspi.StateType.ACTIVE):
                    return frame
        if len(frames) == 1 and window.pid and app.get_process_id() == window.pid:
            return frames[0]
    return None


class AtspiBrowser:
    """``BrowserBackend`` for Firefox and the Chromium family."""

    def __init__(self, glib: GLibLoop, atspi: Any | None = None) -> None:
        self.glib = glib
        self._atspi = atspi
        self._loaded = atspi is not None

    def _lib(self) -> Any | None:
        if not self._loaded:
            self._atspi = load_atspi()
            self._loaded = True
        return self._atspi

    async def current_url(self, window: WindowInfo) -> str | None:
        if not is_browser(window.app) or window.private:
            return None  # private windows are never read (plan 332, 846)
        return await self.glib.run(self._read, window, timeout=READ_TIMEOUT)

    def _read(self, window: WindowInfo) -> str | None:
        atspi = self._lib()
        if atspi is None:
            return None
        try:
            frame = find_frame(atspi, window)
            if frame is None:
                return None
            if is_private_window(window.app, window.title, frame.get_name() or ""):
                return None
            return find_address(AtspiNode(atspi, frame))
        except Exception as exc:  # GLib.Error from a dead or busy browser: address unknown
            log.debug("address of %s not readable: %s", window.app, exc)
            return None

    # Not in BrowserBackend yet: see docs/dev/requests/integrations-browser-vault.md.
    async def is_private(self, window: WindowInfo) -> bool:
        """Private window by title, or (Chrome) by the frame's accessible name."""
        if window.private or is_private_window(window.app, window.title):
            return True
        if not is_browser(window.app):
            return False

        def name() -> str:
            atspi = self._lib()
            frame = find_frame(atspi, window) if atspi is not None else None
            return (frame.get_name() or "") if frame is not None else ""

        return is_private_window(window.app, await self.glib.run(name, timeout=READ_TIMEOUT))
