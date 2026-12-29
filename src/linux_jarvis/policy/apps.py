"""apps.toml: the mode, each app's and site's permission, the auto-mode deadline (plan 1873-1890).

Only the harness writes it, with tomlkit, keeping the user's comments::

    mode = "balanced"          # careful, balanced or auto
    mode_until = 1767020400.0  # optional: when a timed mode ends ...
    mode_before = "balanced"   # ... and the mode it falls back to
    [apps]
    firefox = "allowed"
    [sites]
    "meubanco.com.br" = "blocked"
    [logins]                   # sites whose vault login auto mode fills without asking
    "mail.google.com" = "approved"
    [rules]                    # harness rules: they only tighten (effect ask or block)
    no-whatsapp-send = { app = "whatsapp", category = "send_change", effect = "block" }
    no-plane-writes = { tool = "mcp", server = "plane", category = "send_change", effect = "block" }

``[[rules]]`` entries with a ``name`` key are read too.

The last state the engine applied is kept in ``$state/policy/applied.toml``. When the
file changes behind the daemon (an editor, or while it was off), tightening applies at
once and loosening waits for a click, exactly like a command (plan 1897-1899).

Tools see ``read_only_paths()`` read-only (the shell module binds them so). Owner: policy (K04).
"""

from __future__ import annotations

import hashlib
import logging
import math
import os
import tempfile
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import tomlkit
from tomlkit.exceptions import TOMLKitError
from tomlkit.toml_document import TOMLDocument

from linux_jarvis.paths import Paths
from linux_jarvis.policy import rules
from linux_jarvis.policy.rules import Effect
from linux_jarvis.policy.types import AppPermission, Category, Mode

log = logging.getLogger(__name__)

DEFAULT_MODE = Mode.BALANCED  # "Equilibrado (padrão)", plan 340


def read_only_paths(p: Paths) -> tuple[Path, ...]:
    """What tools may read but never write: the config dir (apps.toml, rules, mcp.json),
    the engine's own state and the data dir (memory files, the databases with reminders,
    models, the ACP adapter). Memory changes only through remember/forget, with their
    rule gate and secret filter (plan 948-951). The shell module binds these read-only."""
    return (p.config_dir, p.state_dir / "policy", p.data_dir)


def site_matches(site: str, pattern: str) -> bool:
    """A site entry or rule for ``whatsapp.com`` also covers ``web.whatsapp.com``."""
    return site == pattern or site.endswith("." + pattern)


@dataclass(frozen=True)
class Rule:
    """A harness rule. ``effect`` "allow" is accepted but can never loosen anything."""

    name: str
    effect: Effect  # ASK, REFUSE (or DO: has no effect)
    tool: str | None = None
    app: str | None = None
    site: str | None = None
    category: Category | None = None
    server: str | None = None  # an MCP server: matched against ``Action.details["server"]``

    def matches(
        self, tool: str, app: str | None, site: str | None, category: Category, server: str | None = None
    ) -> bool:
        return (
            (self.tool is None or self.tool == tool)
            and (self.app is None or self.app == app)
            and (self.site is None or (site is not None and site_matches(site, self.site)))
            and (self.category is None or self.category == category)
            and (self.server is None or self.server == server)
        )


RULE_EFFECTS = {"allow": Effect.DO, "ask": Effect.ASK, "block": Effect.REFUSE}
RULE_KEYS = ("tool", "app", "site", "server")


@dataclass(frozen=True)
class PolicyState:
    mode: Mode = DEFAULT_MODE
    mode_until: float | None = None
    mode_before: Mode | None = None
    apps: dict[str, AppPermission] = field(default_factory=dict)
    sites: dict[str, AppPermission] = field(default_factory=dict)
    logins: frozenset[str] = frozenset()
    rules: tuple[Rule, ...] = ()


@dataclass(frozen=True)
class Change:
    """One difference between two states. ``looser`` changes need a click."""

    kind: str  # "mode", "app", "site", "login", "rule"
    key: str
    old: Any
    new: Any
    looser: bool


ModeValue = tuple[Mode, float | None, Mode | None]  # (mode, mode_until, mode_before)


def mode_value(s: PolicyState) -> ModeValue:
    return s.mode, s.mode_until, s.mode_before if s.mode_until is not None else None


def _mode_at(value: ModeValue, when: float) -> Mode:
    mode, until, before = value
    return mode if until is None or when < until else (before or DEFAULT_MODE)


def mode_loosens(old: PolicyState, new: PolicyState) -> bool:
    """Mode and deadline as one value: looser when, at some moment from now on, the new
    mode is looser than the old one. So a later or removed deadline of a timed mode, or a
    looser mode to fall back to, is loosening too (plan P3, 1897-1899)."""
    a, b = mode_value(old), mode_value(new)
    moments = [-math.inf, *(u for u in (a[1], b[1]) if u is not None)]
    return any(rules.mode_loosens(_mode_at(a, m), _mode_at(b, m)) for m in moments)


def diff(old: PolicyState, new: PolicyState) -> list[Change]:
    out: list[Change] = []
    if mode_value(old) != mode_value(new):
        out.append(Change("mode", "mode", mode_value(old), mode_value(new), mode_loosens(old, new)))
    for kind, a, b in (("app", old.apps, new.apps), ("site", old.sites, new.sites)):
        for key in sorted(set(a) | set(b)):
            if a.get(key) != b.get(key):
                looser = rules.permission_loosens(a.get(key), b.get(key), site=kind == "site")
                out.append(Change(kind, key, a.get(key), b.get(key), looser))
    for key in sorted(old.logins ^ new.logins):
        out.append(Change("login", key, key in old.logins, key in new.logins, key in new.logins))
    old_rules, new_rules = {r.name: r for r in old.rules}, {r.name: r for r in new.rules}
    for key in sorted(set(old_rules) | set(new_rules)):
        if old_rules.get(key) != new_rules.get(key):
            # Removing or editing a rule can loosen; adding one only tightens.
            out.append(Change("rule", key, old_rules.get(key), new_rules.get(key), key in old_rules))
    return out


def apply(state: PolicyState, changes: list[Change]) -> PolicyState:
    apps, sites, logins = dict(state.apps), dict(state.sites), set(state.logins)
    rule_map = {r.name: r for r in state.rules}
    mode, until, before = state.mode, state.mode_until, state.mode_before
    for c in changes:
        if c.kind == "mode":
            mode, until, before = c.new
        elif c.kind in ("app", "site"):
            target = apps if c.kind == "app" else sites
            if c.new is None:
                target.pop(c.key, None)
            else:
                target[c.key] = c.new
        elif c.kind == "login":
            (logins.add if c.new else logins.discard)(c.key)
        elif c.kind == "rule":
            if c.new is None:
                rule_map.pop(c.key, None)
            else:
                rule_map[c.key] = c.new
    return PolicyState(mode, until, before, apps, sites, frozenset(logins), tuple(rule_map.values()))


# --------------------------------------------------------------------------- parsing


def _perm(value: Any) -> AppPermission | None:
    try:
        return AppPermission(str(value))
    except ValueError:
        return None


def parse(doc: dict[str, Any]) -> tuple[PolicyState, list[str]]:
    """State from a parsed apps.toml, plus problems. A bad value is dropped and reported
    (a dropped app becomes "new" and asks first; a dropped mode becomes careful)."""
    problems: list[str] = []
    try:
        mode = Mode(str(doc.get("mode", DEFAULT_MODE.value)))
    except ValueError:
        problems.append(f"mode {doc.get('mode')!r} is not careful, balanced or auto")
        mode = Mode.CAREFUL
    until = doc.get("mode_until")
    until = float(until) if isinstance(until, (int, float)) and not isinstance(until, bool) else None
    try:
        before = Mode(str(doc["mode_before"])) if "mode_before" in doc else None
    except ValueError:
        before = None
    tables: dict[str, dict[str, AppPermission]] = {"apps": {}, "sites": {}}
    for section, target in tables.items():
        raw = doc.get(section) or {}
        for key, value in raw.items() if isinstance(raw, dict) else []:
            perm = _perm(value)
            if perm is None:
                problems.append(f"[{section}] {key} = {value!r} is not allowed, on_request or blocked")
            else:
                target[str(key)] = perm
    logins_raw = doc.get("logins") or {}
    logins = (
        frozenset(str(k) for k, v in logins_raw.items() if v == "approved")
        if isinstance(logins_raw, dict)
        else frozenset()
    )
    found_rules: list[Rule] = []
    rules_raw = doc.get("rules") or {}
    if isinstance(rules_raw, list):  # [[rules]] with a name each
        named = [(spec.get("name") if isinstance(spec, dict) else None, spec) for spec in rules_raw]
    else:
        named = list(rules_raw.items()) if isinstance(rules_raw, dict) else []
    for name, spec in named:
        rule = _rule(str(name), spec) if name else None
        if rule is None:
            problems.append(f"[rules] {name} needs effect = ask or block and valid fields")
        else:
            found_rules.append(rule)
    state = PolicyState(mode, until, before, tables["apps"], tables["sites"], logins, tuple(found_rules))
    return state, problems


def _rule(name: str, spec: Any) -> Rule | None:
    if not isinstance(spec, dict) or spec.get("effect") not in RULE_EFFECTS:
        return None
    category = None
    if "category" in spec:
        try:
            category = Category(str(spec["category"]))
        except ValueError:
            return None
    opt = {k: str(spec[k]) for k in RULE_KEYS if k in spec}
    return Rule(name, RULE_EFFECTS[spec["effect"]], category=category, **opt)


def _render_rule(rule: Rule) -> Any:
    effect = next(k for k, v in RULE_EFFECTS.items() if v == rule.effect)
    table = tomlkit.inline_table()
    for key in RULE_KEYS:
        if getattr(rule, key) is not None:
            table[key] = getattr(rule, key)
    if rule.category is not None:
        table["category"] = rule.category.value
    table["effect"] = effect
    return table


def render(state: PolicyState, doc: TOMLDocument | None = None) -> TOMLDocument:
    """Write ``state`` into ``doc`` (keeping its comments) or into a new document."""
    if doc is None:
        doc = tomlkit.document()
        doc.add(tomlkit.comment("Permissions. Written by the harness; change them with: jarvis mode, jarvis apps"))
    doc["mode"] = state.mode.value
    for key, value in (("mode_until", state.mode_until), ("mode_before", state.mode_before)):
        if value is None:
            doc.pop(key, None)
        else:
            doc[key] = value.value if isinstance(value, Mode) else value
    for section, values in (("apps", state.apps), ("sites", state.sites)):
        table = doc.get(section)
        if not isinstance(table, dict):
            table = tomlkit.table()
            doc[section] = table
        for key in [k for k in table if k not in values]:
            del table[key]
        for key, perm in values.items():
            table[key] = perm.value
    if state.logins or "logins" in doc:
        doc["logins"] = {k: "approved" for k in sorted(state.logins)}
    if state.rules or "rules" in doc:
        table = tomlkit.table()
        for rule in state.rules:
            table[rule.name] = _render_rule(rule)
        doc["rules"] = table
    return doc


# --------------------------------------------------------------------------- the file


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


class AppsFile:
    """apps.toml on disk plus the applied snapshot. Not thread-safe: core loop only."""

    def __init__(self, path: Path, snapshot: Path) -> None:
        self.path = path
        self.snapshot = snapshot
        self.problems: list[str] = []
        self._doc: TOMLDocument | None = None
        self._digest = ""

    @staticmethod
    def _hash(text: str) -> str:
        return hashlib.sha256(text.encode()).hexdigest()

    def read(self) -> PolicyState | None:
        """The file's state, or None when it does not exist or is not valid TOML."""
        try:
            text = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            self.problems, self._doc, self._digest = [], None, ""
            return None
        self._digest = self._hash(text)
        try:
            self._doc = tomlkit.parse(text)
        except TOMLKitError as exc:
            self.problems = [f"{self.path} is not valid TOML: {exc}"]
            return None
        state, self.problems = parse(self._doc.unwrap())
        return state

    def changed(self) -> bool:
        """True when the file differs from what was last read or written."""
        try:
            text = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return self._digest != ""
        return self._hash(text) != self._digest

    def write(self, state: PolicyState) -> None:
        doc = render(state, self._doc)
        text = tomlkit.dumps(doc)
        _atomic_write(self.path, text)
        self._doc, self._digest = doc, self._hash(text)
        self.save_snapshot(state)

    def load_snapshot(self) -> PolicyState | None:
        try:
            state, _ = parse(tomlkit.parse(self.snapshot.read_text(encoding="utf-8")).unwrap())
        except (OSError, TOMLKitError):
            return None
        return state

    def save_snapshot(self, state: PolicyState) -> None:
        _atomic_write(self.snapshot, tomlkit.dumps(render(state)))


def with_mode(state: PolicyState, mode: Mode, until: float | None) -> PolicyState:
    """``state`` in ``mode``; with ``until``, falls back to the current mode at that time."""
    if until is None:
        return replace(state, mode=mode, mode_until=None, mode_before=None)
    before = state.mode_before if state.mode_until is not None else state.mode
    return replace(state, mode=mode, mode_until=until, mode_before=before)
