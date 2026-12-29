"""Tool ``run``: one bash command line (plan 1752-1755, 2019-2061).

Inputs: command, changes, cwd, timeout. Category: read in the box; with changes,
from the command lists (shell.classify). Owner: shell (K06).
"""

from linux_jarvis import brand, errors
from linux_jarvis.policy.types import Action
from linux_jarvis.tools.result import ToolResult, fail, ok
from linux_jarvis.tools.runtime import Done, authorized, host, long_text, require_request, tool

MAX_TIMEOUT = 600
HIDDEN = f"[output hidden: the secret filter is not running; see {brand.SLUG} doctor]"


def filtered(text: str) -> str:
    """``text`` through the secret filter before it reaches Claude or outputs/ (plan
    2593-2596). Fails closed: without the filter the text is withheld, but the caller
    still reports what happened (exit code, undo copy)."""
    try:
        return host().backends.secrets.redact(text)
    except errors.JarvisError:
        return HIDDEN if text else text


def timeout_hint(timeout: int) -> str:
    """What to try after a timeout (acceptance-3, task 1: a cold-cache grep over ~ hit 30 s
    and Claude gave up on a file it would have found). Advice only: the command itself is
    never changed behind Claude's back."""
    # acceptance-4: over this ~ the same grep took 144 s, and 29 s with --exclude-dir='.?*'
    # (flatpak/snap trees under hidden folders), so that exclude leads the advice.
    again = (
        f"Run it again over the whole home with --exclude-dir='.?*' (skips every hidden folder; the "
        f"user's files are almost never there) and a longer timeout (timeout=120, up to {MAX_TIMEOUT}). "
        if timeout < MAX_TIMEOUT
        else "Use terminal for longer searches, with --exclude-dir='.?*'. "
    )
    return (
        again + "Do not narrow to a few usual folders: that can miss the file. find -name/-newer for names "
        "and dates. Output piped into head or xargs stays buffered until grep ends: add --line-buffered."
    )


@tool
async def run(command: str, changes: bool = False, cwd: str = "", timeout: int = 30) -> ToolResult:
    """Run a bash command line. It runs in a read-only box without network unless
    changes=true (to write, install or use the network). Returns exit code and output.
    Find a file by its words: run localsearch search alone first; grep only if it finds nothing."""
    if not command.strip():
        return fail("the command is empty", "Pass the command line to run.")
    if not 1 <= timeout <= MAX_TIMEOUT:
        return fail(f"timeout must be 1 to {MAX_TIMEOUT} seconds", "Use a smaller timeout or schedule a check.")
    req = require_request()
    shell = host().backends.shell
    plan = shell.classify(command, changes=changes, cwd=cwd or None)
    action = Action(
        "run",
        plan.category,
        f"run {plan.command}",
        fields={"Command": plan.command, "Folder": cwd or "~"},
        details={"sandboxed": plan.sandboxed, "touches": plan.touches, "changes": changes},
    )

    async def perform() -> Done:
        out = await shell.run(plan, cwd=cwd or None, timeout=float(timeout), cancel=req.cancel)
        if out.cancelled:
            return Done(fail("cancelled by the user", "Stop and say it was cancelled."), undo=out.undo)
        if out.timed_out:
            so_far = long_text(filtered(out.output), "run").strip()
            body = f"output before it stopped:\n{so_far}" if so_far else "no output before it stopped"
            return Done(fail(f"the command took over {timeout} s and was stopped", timeout_hint(timeout), text=body))
        head = f"exit: {out.exit_code}"
        if plan.note:
            head += f"\nnote: {plan.note}"
        body = f"{head}\n{long_text(filtered(out.output), 'run')}".rstrip()
        if out.exit_code != 0:
            # Logged as failed; the output still reaches Claude (grep's 1 is "no match").
            why = f"the command exited with code {out.exit_code}"
            return Done(fail(why, "Read its output below before trying again.", text=body), undo=out.undo)
        return Done(ok(body), undo=out.undo)

    return await authorized(action, perform)


TOOL = run
