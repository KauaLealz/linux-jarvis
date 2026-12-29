"""Per-action permission for the user's MCP tools (R2; plan 1840-1864, 2451-2453).

* A tool whose name only reads (list, get, search...) or that says ``readOnlyHint`` is
  a read candidate; the user approves all of a server's read candidates at once, at
  import. Approved ones are ``read``; the rest stay ``send_change``.
* A Plane-style tool with an ``action`` argument (enum) is decided by that argument:
  ``work_items(action="list")`` reads, ``work_items(action="delete")`` changes.
* Paying, refunding, giving access and deleting for good are ``user_only`` (plan
  1862-1866: "Só você"), whatever else the name says.
* Anything else is ``send_change``. A tool or action value that was not there when the
  user approved (``mcp-actions.json``) is ``sensitive``.
* The live listing can only make a decision stricter (a tool that now says
  ``destructiveHint`` stops being a read).
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from linux_jarvis.policy.types import Category, strictest

from . import config

READ_WORDS = frozenset(
    (  # noqa: SIM905 - a word list reads better as one string
        "list ls get read fetch search find count show describe view retrieve lookup look "
        "status info browse inspect preview stat stats summary summarize"
    ).split()
)
CHANGE_WORDS = frozenset(
    (  # noqa: SIM905 - a word list reads better as one string
        "create add new insert update edit modify change set put patch write save store upload delete remove "
        "del rm destroy drop purge clear reset archive unarchive move rename copy send post publish reply "
        "forward comment assign unassign invite share unshare close reopen merge deploy run exec execute "
        "start stop restart cancel approve reject import sync transfer pay purchase buy book schedule trigger "
        "enable disable install uninstall mark label tag apply commit push revert restore grant revoke kill "
        "submit replace complete login logout subscribe unsubscribe"
    ).split()
)

#: "Só você" (plan 1862-1866): pay, refund, give access, delete for good. Verbs only, so
#: ``list_refunds`` or ``list_shared_drives`` still read. Not in READ_WORDS on purpose:
#: ``resolve`` and ``check`` (``resolve_issue``, ``check_in``) and ``query`` (SQL) can change.
USER_ONLY_WORDS = frozenset(
    (  # noqa: SIM905 - a word list reads better as one string
        "pay purchase buy checkout refund charge payout transfer withdraw grant share invite purge destroy wipe erase"
    ).split()
)
DELETE_WORDS = frozenset({"delete", "remove", "del", "rm", "trash"})
FOR_GOOD_WORDS = frozenset({"permanent", "permanently", "forever", "hard"})

ACTION_ARG = "action"

#: Stored per tool: a category name, or {"action": {value: category name}}.
Entry = str | dict[str, dict[str, str]]


def _user_only(ws: set[str]) -> bool:
    if (ws & DELETE_WORDS and ws & FOR_GOOD_WORDS) or {"empty", "trash"} <= ws:
        return True
    # ``get_refund`` only reads: a read word and no change word keeps it a read.
    return bool(ws & USER_ONLY_WORDS) and (not ws & READ_WORDS or bool(ws & CHANGE_WORDS))


def by_name(name: str, annotations: Any = None) -> Category:
    """READ, SEND_CHANGE or USER_ONLY from the name and the MCP annotations.
    User-only wins over change, change wins over read."""
    ws = set(config.words(name))
    read_only = getattr(annotations, "read_only_hint", None)
    destructive = getattr(annotations, "destructive_hint", None)
    if _user_only(ws):
        return Category.USER_ONLY
    if destructive is True or read_only is False or ws & CHANGE_WORDS:
        return Category.SEND_CHANGE
    if read_only is True or ws & READ_WORDS:
        return Category.READ
    return Category.SEND_CHANGE


def action_values(input_schema: Mapping[str, Any]) -> list[str] | None:
    """The enum of the ``action`` argument, when the tool has one."""
    props = input_schema.get("properties")
    if not isinstance(props, Mapping):
        return None
    spec = props.get(ACTION_ARG)
    if not isinstance(spec, Mapping):
        return None
    values = spec.get("enum")
    if values is None:
        for alt in spec.get("anyOf") or spec.get("oneOf") or []:
            if isinstance(alt, Mapping) and "enum" in alt:
                values = alt["enum"]
                break
            if isinstance(alt, Mapping) and "const" in alt:
                values = [*(values or []), alt["const"]]
    if values is None and "const" in spec:
        values = [spec["const"]]
    if values is None:
        return [] if ACTION_ARG in props else None  # free-text action: every value is new
    return [str(v) for v in values]


def classify(tool: Any) -> Entry:
    """Proposed entry for one live tool (``mcp_types.Tool``-like: name, annotations, input_schema)."""
    values = action_values(tool.input_schema or {})
    if values is not None:
        destructive = getattr(tool.annotations, "destructive_hint", None) is True
        floor = Category.SEND_CHANGE if destructive else Category.READ
        return {ACTION_ARG: {v: strictest(floor, by_name(v, None)).value for v in values}}
    return by_name(tool.name, tool.annotations).value


def read_candidates(entries: Mapping[str, Entry]) -> list[str]:
    """Labels of the read actions: ``search_projects``, ``work_items list``."""
    out: list[str] = []
    for name, entry in entries.items():
        if isinstance(entry, dict):
            out += [f"{name} {v}" for v, c in entry.get(ACTION_ARG, {}).items() if c == Category.READ]
        elif entry == Category.READ:
            out.append(name)
    return out


def without_reads(entries: Mapping[str, Entry]) -> dict[str, Entry]:
    """The user did not approve reading: every read becomes send_change."""

    def down(c: str) -> str:
        return Category.SEND_CHANGE.value if c == Category.READ else c

    out: dict[str, Entry] = {}
    for name, entry in entries.items():
        if isinstance(entry, dict):
            out[name] = {ACTION_ARG: {v: down(c) for v, c in entry.get(ACTION_ARG, {}).items()}}
        else:
            out[name] = down(entry)
    return out


def decide(stored: Entry | None, live: Any | None, args: Mapping[str, Any]) -> tuple[Category, str | None]:
    """Final category for one call, and the ``action`` value when the tool has one."""
    action = args.get(ACTION_ARG)
    action_s = action if isinstance(action, str) else None
    if stored is None:
        return Category.SENSITIVE, action_s
    if isinstance(stored, dict):
        known = stored.get(ACTION_ARG, {})
        if action_s is None or action_s not in known:
            return Category.SENSITIVE, action_s
        category = Category(known[action_s])
        if live is not None:
            now = classify(live)
            if isinstance(now, dict):
                category = strictest(category, Category(now[ACTION_ARG].get(action_s, Category.SENSITIVE.value)))
            else:
                category = strictest(category, Category.SENSITIVE)  # the tool lost its action enum
        return category, action_s
    category = Category(stored)
    if live is not None:
        now = classify(live)
        category = strictest(category, Category(now) if isinstance(now, str) else Category.SENSITIVE)
    return category, action_s


# --------------------------------------------------------------------------- approvals file


class Approvals:
    """``~/.config/jarvis/mcp-actions.json``: what each server's actions were when the
    user approved them. ``{"servers": {"plane": {"work_items": {...}, "search": "read"}}}``"""

    def __init__(self, path: Path) -> None:
        self.path = path

    def _all(self) -> dict[str, dict[str, Entry]]:
        servers = config.read_json(self.path).get("servers")
        return servers if isinstance(servers, dict) else {}

    def get(self, server: str) -> dict[str, Entry] | None:
        entry = self._all().get(server)
        return entry if isinstance(entry, dict) else None

    def set(self, server: str, entries: Mapping[str, Entry]) -> None:
        servers = self._all()
        servers[server] = dict(entries)
        config.write_json(self.path, {"version": 1, "servers": servers})
