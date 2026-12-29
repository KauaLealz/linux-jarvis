"""``jarvis mcp`` (list, import, on, off): R1 and the read approval of R2.

``import`` reads the servers already in Claude Code's ``~/.claude.json`` (user and
per-project), shows each one (command name or host only, never tokens) and asks which
to turn on. Turning one on moves its tokens to the keyring, writes the entry with
``${VAR}`` references to mcp.json, connects, lists the tools and asks once whether the
actions that only read may run without asking (plan 2451-2453).

``ask`` is None when nobody can answer (a client that does not show questions): then
``import`` only lists, an explicit name is taken as the choice, and reading is not
approved (every action follows the mode) until the user runs ``jarvis mcp on <name>``
in a terminal.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any

from linux_jarvis.errors import JarvisError
from linux_jarvis.i18n import t
from linux_jarvis.policy.types import AskChannel, Question

from . import classify, config
from .backend import McpManager

Step = Callable[[bool, str], Awaitable[None]]


async def _no_step(ok: bool, text: str) -> None:
    return None


def server_rows(mgr: McpManager) -> list[dict[str, Any]]:
    mgr.reload()
    rows: list[dict[str, Any]] = []
    for name, entry in mgr.entries.items():
        conn = mgr.connections.get(name)
        rows.append(
            {
                "name": name,
                "on": config.enabled(entry),
                "up": bool(conn and conn.up),
                "tools": len(conn.tools) if conn and conn.up else 0,
                "error": f"{conn.error.what} {conn.error.fix}" if conn and conn.error else "",
            }
        )
    return rows


def list_servers(mgr: McpManager) -> dict[str, Any]:
    if mgr.load_error is not None:
        raise mgr.load_error
    rows = server_rows(mgr)
    return {"servers": rows, **({} if rows else {"message": t("mcp.list.none")})}


def _source(found: config.Found) -> str:
    if not found.source:
        return t("mcp.import.from_global")
    return t("mcp.import.from_project", project=Path(found.source).name or found.source)


async def import_servers(
    mgr: McpManager,
    *,
    name: str | None,
    ask: AskChannel | None,
    step: Step = _no_step,
    claude_json: Path | None = None,
    keyring_set: Callable[[Mapping[str, str]], None] = config.keyring_set,
) -> dict[str, Any]:
    if mgr.load_error is not None:
        raise mgr.load_error
    found = config.read_claude_code(claude_json or config.claude_json_path())
    if name:
        found = [f for f in found if f.name == name]
        if not found:
            raise JarvisError(t("mcp.err.unknown.what", server=name), t("mcp.err.unknown.fix"), code="mcp_unknown")
    if not found:
        return {"servers": server_rows(mgr), "message": t("mcp.import.none"), "found": []}
    names = [f.name for f in found]
    if ask is None and not name:
        message = t("mcp.import.found", n=len(found), names=", ".join(names)) + "\n" + t("mcp.import.pick")
        return {"servers": server_rows(mgr), "message": message, "found": names}
    turned_on: list[str] = []
    notes: list[str] = []
    for f in found:
        if f.name in mgr.entries:
            notes.append(t("mcp.import.already", server=f.name, file=mgr.paths.mcp_file.name))
            continue
        if ask is not None and not name:
            ext = config.externalize(f.name, f.entry)
            label, value = config.describe(f.entry)
            fields = {
                t("mcp.import.field.type"): config.kind_of(f.entry),
                t(label): value,
                t("mcp.import.field.from"): _source(f),
            }
            if ext.secrets:
                fields[t("mcp.import.field.secrets")] = t(
                    "mcp.import.secrets", n=len(ext.secrets), file=mgr.paths.mcp_file.name
                )
            del ext
            answer = await ask.ask(Question(t("mcp.import.ask", server=f.name), fields))
            if not answer.yes:
                continue
        notes.append(await enable(mgr, f.name, f.entry, ask=ask, step=step, keyring_set=keyring_set))
        turned_on.append(f.name)
    head = t("mcp.import.done", names=", ".join(turned_on)) if turned_on else t("mcp.import.nothing")
    return {"servers": server_rows(mgr), "message": "\n".join([head, *notes]), "found": names}


async def enable(
    mgr: McpManager,
    name: str,
    entry: Mapping[str, Any],
    *,
    ask: AskChannel | None,
    step: Step = _no_step,
    keyring_set: Callable[[Mapping[str, str]], None] = config.keyring_set,
) -> str:
    """Write ``entry`` (tokens to the keyring), connect and approve reading. Returns a note."""
    ext = config.externalize(name, entry)
    if ext.secrets:
        await asyncio.to_thread(keyring_set, ext.secrets)
        await step(True, t("mcp.step.keyring", n=len(ext.secrets), server=name))
    clean = ext.entry
    clean.pop("disabled", None)
    ext.secrets.clear()
    del ext
    servers = config.load_servers(mgr.paths.mcp_file)
    servers[name] = clean
    config.save_servers(mgr.paths.mcp_file, servers)
    mgr.reload(force=True)
    return await approve(mgr, name, ask=ask, step=step)


async def approve(mgr: McpManager, name: str, *, ask: AskChannel | None, step: Step = _no_step) -> str:
    """Connect, classify every tool and ask once about the ones that only read."""
    mgr.reload()
    conn = mgr.connections[name]
    try:
        await conn.ensure(force=True)
    except JarvisError as exc:
        await step(False, t("mcp.step.failed", server=name, what=exc.what))
        return f"{exc.what}\n{exc.fix}"
    await step(True, t("mcp.step.connected", server=name, n=len(conn.tools)))
    entries = {tl.name: classify.classify(tl) for tl in conn.tools}
    reads = classify.read_candidates(entries)
    if not reads:
        mgr.approvals.set(name, entries)
        return t("mcp.reads.approved", server=name, n=0)
    approved = False
    if ask is not None:  # every name: one yes approves all of them, so the user sees all of them
        shown = ", ".join(reads)
        answer = await ask.ask(Question(t("mcp.reads.ask", n=len(reads), server=name), {t("mcp.reads.field"): shown}))
        approved = answer.yes
    mgr.approvals.set(name, entries if approved else classify.without_reads(entries))
    key = "mcp.reads.approved" if approved else "mcp.reads.not_approved"
    return t(key, server=name, n=len(reads))


async def turn_on(
    mgr: McpManager,
    name: str,
    *,
    ask: AskChannel | None,
    step: Step = _no_step,
    claude_json: Path | None = None,
    keyring_set: Callable[[Mapping[str, str]], None] = config.keyring_set,
) -> dict[str, Any]:
    if mgr.load_error is not None:
        raise mgr.load_error
    servers = config.load_servers(mgr.paths.mcp_file)
    if name not in servers:  # not imported yet: bring it from Claude Code
        return await import_servers(
            mgr, name=name, ask=ask, step=step, claude_json=claude_json, keyring_set=keyring_set
        )
    if not config.enabled(servers[name]):
        servers[name].pop("disabled", None)
        config.save_servers(mgr.paths.mcp_file, servers)
    mgr.reload(force=True)
    if ask is None and mgr.approvals.get(name) is not None:
        note = ""
        try:
            await mgr.connections[name].ensure(force=True)
        except JarvisError as exc:
            note = f"\n{exc.what}\n{exc.fix}"
    else:
        note = "\n" + await approve(mgr, name, ask=ask, step=step)
    return {"servers": server_rows(mgr), "message": t("mcp.on.done", server=name) + note}


async def turn_off(mgr: McpManager, name: str) -> dict[str, Any]:
    if mgr.load_error is not None:
        raise mgr.load_error
    servers = config.load_servers(mgr.paths.mcp_file)
    if name not in servers:
        raise JarvisError(t("mcp.err.unknown.what", server=name), t("mcp.err.unknown.fix"), code="mcp_unknown")
    servers[name]["disabled"] = True
    config.save_servers(mgr.paths.mcp_file, servers)
    conn = mgr.connections.pop(name, None)
    if conn is not None:
        await conn.close()
    mgr.reload(force=True)
    return {"servers": server_rows(mgr), "message": t("mcp.off.done", server=name)}
