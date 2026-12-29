"""Tool ``open``: an app, site, file or folder (plan 1759-1760). Category: open.

A Gmail compose link or a Calendar new-event link shows its real data in the question:
recipients, subject and the whole text (E2), date, time and guests (E4), plan 686-693.
Owner: desktop (K10/K11).
"""

from linux_jarvis.integrations.browser.links import fields_from_link
from linux_jarvis.policy.types import Action, Category
from linux_jarvis.tools.result import ToolResult, fail, ok
from linux_jarvis.tools.runtime import authorized, host, long_text, require_request, tool


@tool
async def open_(target: str, app: str = "") -> ToolResult:
    """Open an app, website, file or folder, optionally with a given app. Prefer exact
    links (search, message, compose) to menus. Returns the new window's elements."""
    if not target.strip():
        return fail("target is empty", "Pass an app name, URL, file or folder.")
    req = require_request()
    desktop = host().backends.desktop
    resolved = await desktop.resolve_open(target, app or None)
    link = fields_from_link(target.strip()) if target.strip().startswith("https://") else None
    action = Action(
        "open",
        Category.OPEN,
        f"open {resolved.summary or target}",
        app=resolved.app,
        site=resolved.site,
        fields={"Open": target, **({"App": resolved.app} if resolved.app else {}), **(link or {})},
        details={"kind": resolved.kind},
    )

    async def perform() -> ToolResult:
        snap = await desktop.open(resolved, cancel=req.cancel)
        return ok(long_text(snap.text, "open"))

    return await authorized(action, perform)


TOOL = open_
