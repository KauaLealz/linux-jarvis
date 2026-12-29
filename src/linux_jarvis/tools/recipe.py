"""Tool ``recipe``: routines that worked before (plan 1785-1787, 2377-2399).

Steps are calls to the same tools, so each step goes through policy when it runs.
When a step may need a yes (anything above opening and reading), every step is shown
together at the start, in one question from policy (``approve_list``, plan 1109); the
run then happens inside ``tools.runtime.approving(token)``, so policy answers those
steps from that yes (logged as "user:list"). Any other question still reaches the
user, a step stricter than the list asks on its own, and after the conversation read
someone else's text, sending, publishing, installing and deleting ask again (plan
1104-1108). A step the user or policy refused stops the run without counting as a
failure.
After the steps, ``check`` proves it worked (windows open, files present). Two
failures in a row retire a recipe until it is redone; on the third run the result
suggests offering to schedule it (plan 937). Owner: memory (K24).
"""

import asyncio
import os
import time
from typing import Any, Literal

from linux_jarvis import errors
from linux_jarvis.i18n import t
from linux_jarvis.memory.api import Recipe
from linux_jarvis.memory.events import RecipeRepeated
from linux_jarvis.memory.recipes import UNKNOWN_TRIPS
from linux_jarvis.policy.types import Action, Category, PolicyControls, RequestContext, strictest
from linux_jarvis.tools.result import ToolResult, fail, ok
from linux_jarvis.tools.runtime import NEXT_REFUSED, approving, authorized, host, require_request, tool

#: How long the check waits for windows to appear after the last step.
CHECK_WAIT = 5.0
REPEAT_OFFER = 3


def _fill(value: Any, params: dict[str, str]) -> Any:
    if isinstance(value, str):
        for k, v in params.items():
            value = value.replace("{" + k + "}", v)
        return value
    if isinstance(value, dict):
        return {k: _fill(v, params) for k, v in value.items()}
    if isinstance(value, list):
        return [_fill(v, params) for v in value]
    return value


def _summary(name: str, args: dict[str, Any]) -> str:
    return f"{name} " + ", ".join(f"{k}={v}" for k, v in args.items())


async def _category(name: str, args: dict[str, Any]) -> Category:
    """The category a step will propose when it runs (no side effects)."""
    backends = host().backends
    try:
        if name == "run":
            plan = backends.shell.classify(
                str(args.get("command", "")), changes=bool(args.get("changes")), cwd=args.get("cwd") or None
            )
            return plan.category
        if name == "terminal":
            if args.get("command"):
                return backends.shell.classify(str(args["command"]), changes=True, cwd=args.get("cwd") or None).category
            return {"read": Category.READ, "list": Category.READ, "open": Category.OPEN}.get(
                str(args.get("action")), Category.EDIT
            )
        if name == "act":
            win = await backends.desktop.window(args.get("window") or None)
            plan = await backends.desktop.plan_act(win, list(args.get("steps") or []))
            return strictest(plan.category, Category.LOGIN if plan.has_login else Category.READ)
    except errors.JarvisError:
        return Category.SENSITIVE  # unknown: the strictest that still asks
    return {
        "open": Category.OPEN,
        "look": Category.READ,
        "recall": Category.READ,
        "remember": Category.SENSITIVE if args.get("kind") == "rule" else Category.READ,
        "forget": Category.EDIT,
        "schedule": Category.READ if args.get("action") == "list" else Category.EDIT,
        "listen": Category.SENSITIVE if args.get("action") == "start" else Category.READ,
    }.get(name, Category.SENSITIVE)


async def _check(check: dict[str, Any], req: RequestContext) -> str:
    """Empty when the proof holds, else what is missing."""
    desktop = host().backends.desktop
    missing: list[str] = []
    deadline = time.monotonic() + CHECK_WAIT
    for title in [str(w) for w in check.get("windows", [])]:
        while True:
            try:
                await desktop.window(title)
                break
            except errors.JarvisError:
                if time.monotonic() >= deadline:
                    missing.append(f"window {title!r} is not open")
                    break
                req.cancel.check()
                await asyncio.sleep(0.5)
    for path in [str(p) for p in check.get("files", [])]:
        if not os.path.exists(os.path.expanduser(path)):  # noqa: ASYNC240 - one stat per file
            missing.append(f"file {path} is missing")
    return "; ".join(missing)


async def _run(
    recipe: Recipe, steps: list[tuple[str, dict[str, Any]]], kinds: list[Category], values: dict[str, str]
) -> ToolResult:
    from linux_jarvis.tools import call

    req = require_request()
    # The yes covers every step up to the strictest one, so all of them are shown.
    # shortcut: asks whenever a step is above open/read, so in balanced or auto mode a
    # recipe that only edits asks once although its steps alone would not; evolve when
    # policy can tell which actions would ask (docs/dev/requests/memory.md, request 18).
    token: str | None = None
    policy = host().policy
    if any(c.rank > Category.OPEN.rank for c in kinds) and isinstance(policy, PolicyControls):
        listed = [Action(n, c, _summary(n, a)) for (n, a), c in zip(steps, kinds, strict=True)]
        token = await policy.approve_list(t("memory.recipe.ask", recipe=recipe.name), listed, req)
        if token is None:
            return fail(f"the user did not approve the steps of recipe {recipe.name}", NEXT_REFUSED)
    started = time.monotonic()
    lines: list[str] = []
    ok_all = True
    refused = False
    with approving(token):
        for i, (name, args) in enumerate(steps):
            result = await call(name, args)
            lines.append(f"step {i + 1} {name}: {'ok' if result.ok else 'failed: ' + result.reason}")
            if not result.ok:
                ok_all = False
                # A "no" from the user or a policy refusal is not the recipe breaking.
                refused = result.next == NEXT_REFUSED
                break
    if refused:
        return fail(f"recipe {recipe.name} stopped: {lines[-1]}", NEXT_REFUSED)
    if ok_all and recipe.check:
        missing = await _check(_fill(dict(recipe.check), values), req)
        lines.append(f"check: {missing or 'ok'}")
        ok_all = not missing
    ms = int((time.monotonic() - started) * 1000)
    # The turn's trips to Claude are known only when it ends: memory fills them in.
    updated = await host().backends.recipes.record_run(recipe.name, ok=ok_all, ms=ms, trips=UNKNOWN_TRIPS)
    text = "\n".join(lines)
    if not ok_all:
        retired = " It failed twice in a row and is out of use until saved again." if updated.retired else ""
        return fail(f"recipe {recipe.name} stopped: {lines[-1]}.{retired}", "Fix the recipe or do it by hand.")
    if updated.runs == REPEAT_OFFER:
        host().bus.post(RecipeRepeated(name=recipe.name, runs=updated.runs))
        text += "\n" + t("memory.repeat_hint")
    return ok(text)


@tool
async def recipe(
    action: Literal["run", "save", "list", "show", "delete"],
    name: str = "",
    params: dict[str, str] | None = None,
    steps: list[dict[str, Any]] | None = None,
    check: dict[str, Any] | None = None,
) -> ToolResult:
    """Tasks that worked before. run one with params; save steps (each {"tool":{args}},
    with {param} placeholders) and the check proving it worked; list; show; delete."""
    store = host().backends.recipes
    if action == "list":

        async def listing() -> ToolResult:
            items = await store.list()
            return ok(
                "\n".join(f"{r.name} ({'out of use' if r.retired else f'worked {r.runs} times'})" for r in items)
                or "no recipes"
            )

        return await authorized(Action("recipe", Category.READ, "list recipes"), listing)
    if not name:
        return fail(f"{action} needs name", "Call recipe with action=list to see the names.")
    if action == "save":
        if not steps:
            return fail("save needs steps", "Pass the steps that worked.")
        bad = [s for s in steps if not isinstance(s, dict) or len(s) != 1]
        if bad:
            return fail('each step must be one tool call, like {"open": {"target": "..."}}', "Fix the steps.")
        if any("recipe" in s for s in steps):
            return fail("a recipe cannot run another recipe", "Copy the other recipe's steps instead.")
        found_params = sorted({p for s in steps for p in _placeholders(s)})
        new = Recipe(
            name=name,
            steps=steps,
            check=check or {},
            params={p: {"default": (params or {}).get(p, "")} for p in found_params},
        )
        act = Action("recipe", Category.EDIT, f"save recipe {name}", fields={"Recipe": name})

        async def save() -> ToolResult:
            saved = await store.save(new)
            return ok(f"saved recipe {saved.name} with {len(saved.steps)} steps")

        return await authorized(act, save)
    found = await store.get(name)
    if found is None:
        return fail(f"no recipe {name}", "Call recipe with action=list.")
    if action == "show":
        return await authorized(Action("recipe", Category.READ, f"show recipe {name}"), lambda: _show(found))
    if action == "delete":

        async def delete() -> ToolResult:
            return ok(f"deleted recipe {name}") if await store.delete(name) else fail(f"no recipe {name}")

        return await authorized(Action("recipe", Category.EDIT, f"delete recipe {name}"), delete)
    if found.retired:
        return fail(f"recipe {name} failed twice in a row", "Do the task step by step, then save it again.")
    values = {k: str(spec.get("default", "")) for k, spec in found.params.items()} | (params or {})
    filled = [(n, _fill(dict(a), values)) for step in found.steps for n, a in step.items()]
    kinds = [await _category(n, a) for n, a in filled]
    if Category.USER_ONLY in kinds:
        step = kinds.index(Category.USER_ONLY) + 1
        return fail(f"step {step} of recipe {name} is something only the user can do", NEXT_REFUSED)
    # Starting a recipe only reads it; each step is authorized when it runs, and the
    # steps that may ask are approved together inside ``_run``.
    fields = {"Recipe": found.name} | {f"Step {i + 1}": _summary(n, a) for i, (n, a) in enumerate(filled)}
    act = Action("recipe", Category.READ, f"run recipe {found.name}", fields=fields)
    return await authorized(act, lambda: _run(found, filled, kinds, values))


def _placeholders(value: Any) -> set[str]:
    import re

    if isinstance(value, str):
        return set(re.findall(r"\{([A-Za-z_][A-Za-z0-9_]*)\}", value))
    if isinstance(value, dict):
        return {p for v in value.values() for p in _placeholders(v)}
    if isinstance(value, list):
        return {p for v in value for p in _placeholders(v)}
    return set()


async def _show(r: Recipe) -> ToolResult:
    state = "out of use (failed twice)" if r.retired else f"worked {r.runs} times"
    return ok(
        f"{r.name} ({state}): says {list(r.says)}; params {dict(r.params)}; "
        f"steps {list(r.steps)}; check {dict(r.check)}"
    )


TOOL = recipe
