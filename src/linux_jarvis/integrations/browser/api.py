"""Contract of the browser backend (K13): the tab address decides the site permission.

Registered with ``ctx.backends.register("browser", impl)``. Owner:
integrations-browser-vault. Plan: lines 2013-2016.

The pure helpers below (no I/O, stdlib only) are the one implementation everyone uses:
desktop marks private windows with ``is_private_window``, policy finds the ``[sites]``
entry with ``lookup_site``, tools and the vault compare hosts with ``host_of``.

Owner of this file: foundation (K02). Shared contract.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from linux_jarvis import errors
from linux_jarvis.desktop.api import WindowInfo
from linux_jarvis.integrations.browser.address import host_of, is_private_window
from linux_jarvis.integrations.browser.sites import lookup_site, site_keys

__all__ = [
    "BrowserBackend",
    "NotBuiltBrowser",
    "host_of",
    "is_private_window",
    "lookup_site",
    "site_keys",
]


@runtime_checkable
class BrowserBackend(Protocol):
    async def current_url(self, window: WindowInfo) -> str | None:
        """Address of the active tab of a browser window; None for other apps."""
        ...


class NotBuiltBrowser:
    async def current_url(self, window: WindowInfo) -> str | None:
        raise errors.not_built("feature.browser")
