"""Tool ``terminal``: visible tmux terminals (plan 1756-1757, 2063-2077).

Inputs: action, id, command, cwd. Category: the same as ``run`` for the command,
but anything that changes something is at least sensitive (no write box, no undo
copy in a terminal). Owner: shell (K06).
"""

from typing import Literal

from linux_jarvis.policy.types import Action, Category, strictest
from linux_jarvis.shell.api import TerminalView
from linux_jarvis.tools.result import ToolResult, fail, ok
from linux_jarvis.tools.run import filtered
from linux_jarvis.tools.runtime import authorized, host, long_text, require_request, tool


def _render(view: TerminalView | list[TerminalView]) -> str:
    # Titles and screens go through the secret filter (a password just typed, a .env).
    if isinstance(view, list):
        return "\n".join(f"{v.id}: {v.state} {filtered(v.title)}".rstrip() for v in view) or "no terminals"
    return f"terminal {view.id}: {view.state}\n{long_text(filtered(view.screen), 'terminal')}".rstrip()


@tool
async def terminal(
    action: Literal["open", "send", "read", "close", "list"],
    id: str = "",
    command: str = "",
    cwd: str = "",
) -> ToolResult:
    """Terminals the user sees, for long tasks and Claude Code. open starts one (with
    command in cwd); send types command into id; read returns screen and state; close;
    list. State changes arrive as events: never poll."""
    if action in ("send", "read", "close") and not id:
        return fail(f"{action} needs the terminal id", "Call terminal with action=list to see the ids.")
    if action == "send" and not command.strip():
        return fail("send needs a command", "Pass the command line to type.")
    req = require_request()
    shell = host().backends.shell
    note = ""
    if command:
        plan = shell.classify(command, changes=True, cwd=cwd or None)
        # The final form is what gets typed: rm becomes gio trash here too.
        category, text, note = plan.category, plan.command, plan.note
        if category not in (Category.READ, Category.OPEN):
            # A terminal has no write box: the files that run by themselves are not
            # read-only there and no undo copy is kept, so any change asks first.
            category = strictest(category, Category.SENSITIVE)
        elif action == "send" and category == Category.OPEN:
            # It runs in the terminal's folder, not in cwd: claude started there could
            # read secret folders that classify never saw.
            category = Category.SENSITIVE
    else:
        category = {"read": Category.READ, "list": Category.READ, "open": Category.OPEN}.get(action, Category.EDIT)
        text = ""
    summary = f"terminal {action}" + (f" {id}" if id else "") + (f": {text}" if text else "")
    act = Action("terminal", category, summary, fields={"Command": text, "Folder": cwd or "~"} if text else {})

    async def perform() -> ToolResult:
        view = await shell.terminal(action, id=id or None, command=text or None, cwd=cwd or None, cancel=req.cancel)
        return ok(_render(view) + (f"\nnote: {note}" if note else ""))

    return await authorized(act, perform)


TOOL = terminal
