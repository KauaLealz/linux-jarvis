"""Tool ``act``: several steps in one window, stop at the first failure (plan 1765-1766, 1797-1821).

Category: from the elements the steps touch (desktop.plan_act); login steps are
filled from the vault without Claude seeing the password. Never in terminals.
``{"password": "copy|generate|save"}`` (S2, K27) works with the vault for the tab's site:
copy puts the saved password on the clipboard, generate saves a new one and fills it in,
save stores the password the user copied. Claude gets only what the vault says, never a
password (plan 1017-1018, 1023).
Owner: desktop (K10/K11); the login part: integrations-browser-vault (K14, K27).
"""

import datetime as dt
from typing import Any

from linux_jarvis.desktop.api import STEP_KINDS, ActPlan
from linux_jarvis.integrations.browser.links import email_fields, event_fields
from linux_jarvis.integrations.vault.api import Credentials, LoginCandidate
from linux_jarvis.integrations.vault.backend import RbwVault, SaveTarget, site_target
from linux_jarvis.policy.types import Action, Category
from linux_jarvis.tools.result import ToolResult, fail, ok
from linux_jarvis.tools.runtime import authorized, host, host_of, long_text, require_request, site_of, tool

MAX_STEPS = 50
EXTRA_KEYS = {"text", "to"}
PASSWORD_KINDS = ("copy", "generate", "save")


def _check_steps(steps: list[dict[str, Any]]) -> str:
    if not steps:
        return "steps is empty"
    if len(steps) > MAX_STEPS:
        return f"at most {MAX_STEPS} steps per call"
    for i, step in enumerate(steps):
        kinds = [k for k in step if k in STEP_KINDS]
        unknown = set(step) - set(STEP_KINDS) - EXTRA_KEYS
        if len(kinds) != 1 or unknown:
            return f"step {i} must have exactly one of {', '.join(STEP_KINDS)}"
        if "fill" in step and "text" not in step:
            return f"step {i}: fill needs text"
    kinds = [s["password"] for s in steps if "password" in s]
    if kinds:
        if len(kinds) > 1 or kinds[0] not in PASSWORD_KINDS:
            return 'one {"password": "copy|generate|save"} step per call'
        if kinds[0] != "generate" and len(steps) > 1:
            return "a password copy or save step goes alone in its act call"
        if any("login" in s for s in steps):
            return "a login and a password step cannot share a call"
    return ""


def _when(text: str) -> dt.date | dt.datetime:
    return dt.datetime.fromisoformat(text) if "T" in text else dt.date.fromisoformat(text)


def form_fields(fields: dict[str, str]) -> dict[str, str]:
    """E2/E4: the ``email.*``/``event.*`` values desktop read from a Gmail compose box or a
    Calendar event form become the browser module's question fields (plan 686-693)."""
    mail = {k.removeprefix("email."): fields.pop(k) for k in [k for k in fields if k.startswith("email.")]}
    if mail:
        fields.update(email_fields(mail["to"], mail["subject"], mail["text"], cc=mail["cc"], bcc=mail["bcc"]))
    event = {k.removeprefix("event."): fields.pop(k) for k in [k for k in fields if k.startswith("event.")]}
    if event:
        guests = [g for g in event["guests"].split(", ") if g]
        end = _when(event["end"]) if event["end"] else None
        fields.update(event_fields(event["title"], _when(event["start"]), end, guests=guests))
    return fields


@tool
async def act(steps: list[dict[str, Any]], window: str = "") -> ToolResult:
    """Do steps in a window with numbers from the last look; stops at the first failure
    and returns the new list if the window changed. Steps: {"click":n} {"fill":n,"text":s}
    {"keys":"ctrl+s"} {"scroll":n} {"drag":n,"to":m} {"wait":sec} {"login":true} (saved
    login for this site) {"password":"copy|generate|save"} (vault, this site; never shown)
    {"at":[x,y]} (on the last image)."""
    problem = _check_steps(steps)
    if problem:
        return fail(problem, "Fix the steps and call act again.")
    req = require_request()
    if req.proactive:  # the proactive look only reads (plan 1832)
        return fail("the proactive look never acts", "Offer it to the user instead.")
    backends = host().backends
    win = await backends.desktop.window(window or None)
    if win.terminal:
        return fail("act does not click or type in terminals", "Use run or terminal for commands.")
    if win.private:
        return fail("private browser windows are never used", "Tell the user.")
    site = await site_of(win)
    vault_step = next((str(s["password"]) for s in steps if "password" in s), None)
    vault = backends.vault
    s2 = vault if isinstance(vault, RbwVault) else None
    if vault_step is not None and s2 is None:
        return fail("the vault is not running", "Run: jarvis doctor")
    if vault_step in ("copy", "save"):  # vault and clipboard only: nothing in the window is touched
        what = "copy the saved password" if vault_step == "copy" else "save the copied password in the vault"
        plan = ActPlan(Category.READ, f"{what} ({win.app})", {"Window": win.title})
    else:
        plan = await backends.desktop.plan_act(win, steps)
    fields = form_fields(dict(plan.fields))
    candidate: LoginCandidate | None = None
    target: SaveTarget | None = None
    if plan.has_login or any("login" in s for s in steps) or vault_step == "copy":
        url = await backends.browser.current_url(win)
        candidate = await vault.find_login(url or "")
        if candidate is None:
            return fail("no saved login matches this exact site", "Ask the user to sign in themselves.")
        fields.update({"Site": candidate.site, "Login": candidate.item_name})
        site = candidate.site  # the same read that chose the item decides the permission (B8)
    elif vault_step is not None:
        target = site_target(await backends.browser.current_url(win))
        if target is None:
            return fail("this page is not an http or https site", "Open the site in the browser first.")
        fields.update({"Site": target.name, "Saves as": target.name})
        site = target.name
    action = Action(
        "act",
        plan.category,
        plan.summary,
        app=win.app,
        site=site,
        window=win.id,
        fields=fields,
        details={"private": win.private},
    )
    if candidate is not None:
        action = action.stricter(Category.LOGIN)
    if target is not None:
        action = action.stricter(Category.SEND_CHANGE)  # it writes to the vault
    expected = candidate.site if candidate is not None else target.name if target is not None else None

    async def perform() -> ToolResult:
        # The tab may have moved on since the question: check the address again.
        if expected is not None and host_of(await backends.browser.current_url(win)) != expected:
            what = "the login was filled" if vault_step is None else "the password step ran"
            return fail(f"the page changed before {what}", "Look again and ask the user again.")
        if s2 is not None and vault_step == "copy" and candidate is not None:
            return ok(await s2.copy_password(candidate))
        if s2 is not None and vault_step == "save" and target is not None:
            return ok(await s2.save_clipboard_password(target))
        creds: Credentials | None = None
        try:
            if s2 is not None and vault_step == "generate" and target is not None:
                creds = await s2.generate_password(save=target)
            elif candidate is not None:
                creds = await vault.credentials(candidate)
            res = await backends.desktop.act(win, steps, credentials=creds, cancel=req.cancel)
        finally:
            if creds is not None:
                creds.wipe()
        lines = [f"[{s.index}] {'ok' if s.ok else 'failed'}: {s.text}" for s in res.steps]
        if res.changed:
            lines.append(f"changed: {res.changed}")
        if res.snapshot is not None:
            lines.append(res.snapshot.text)
        text = long_text("\n".join(lines), "act")
        failed = next((s for s in res.steps if not s.ok), None)
        if failed is not None:
            done = sum(1 for s in res.steps if s.ok)
            reason = f"step {failed.index} failed: {failed.text} ({done} step(s) before it ran; changed: {res.changed})"
            if res.snapshot is not None:  # plan 1800: the new list when the window changed
                new_list = long_text(res.snapshot.text, "act")
                return fail(reason, "The window changed: retry with the new numbers below.", text=new_list)
            return fail(reason, "Retry with another step, or look again.")
        return ok(text)

    return await authorized(action, perform)


TOOL = act
