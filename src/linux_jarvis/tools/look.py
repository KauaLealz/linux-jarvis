"""Tool ``look``: read a window as a numbered list, or as an image (plan 1762-1763, 1795).

Category: read. Blocked apps are never read; private windows always stay out.
Owner: desktop (K10/K11).
"""

from linux_jarvis.policy.types import Action, Category
from linux_jarvis.tools.result import ToolResult, fail, ok
from linux_jarvis.tools.runtime import authorized, host, long_text, require_request, site_of, tool


@tool
async def look(window: str = "", find: str = "", image: bool = False) -> ToolResult:
    """Read a window (id or title part; default: active) as numbered visible elements,
    valid until the next read. find filters by text. image=true returns a picture: only
    when elements are missing or the picture matters."""
    req = require_request()
    desktop = host().backends.desktop
    win = await desktop.window(window or None)
    if win.private:
        return fail("private browser windows are never read", "Tell the user.")
    action = Action(
        "look",
        Category.READ,
        f"read {win.app}, “{win.title}”",
        app=win.app,
        site=await site_of(win),
        window=win.id,
        details={"image": image, "find": find, "private": win.private},
    )

    async def perform() -> ToolResult:
        snap = await desktop.look(win, find=find or None, image=image, cancel=req.cancel)
        return ok(long_text(snap.text, "look"), image=snap.image_path)

    return await authorized(action, perform)


TOOL = look
