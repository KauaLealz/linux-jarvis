"""Subsystem ``integrations.browser``: registers the tab-address backend (slot ``browser``).
K13; plan 678-704, 2013-2016. Links and confirmation fields live in ``links.py``; seed app
notes for Gmail and Calendar in ``notes/``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from linux_jarvis.integrations.browser.backend import AtspiBrowser
from linux_jarvis.subsystem import Subsystem

if TYPE_CHECKING:
    from linux_jarvis.subsystem import DaemonContext


class BrowserService(Subsystem):
    name = "integrations.browser"

    def __init__(self) -> None:
        self.backend: AtspiBrowser | None = None

    async def start(self, ctx: DaemonContext) -> None:
        self.backend = AtspiBrowser(ctx.glib)
        ctx.backends.register("browser", self.backend)


def create() -> Subsystem:
    return BrowserService()
