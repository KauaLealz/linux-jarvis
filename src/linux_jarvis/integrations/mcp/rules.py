"""The user's rules (R3; plan 975-998, 2459-2462).

``rules.md`` goes into every request, right after Jarvis's instructions; ``rules/<name>.md``
only when that app, site or MCP server is in use (``rules/meet.md`` for meet.google.com,
``rules/plane.md`` for the Plane server). Portuguese or English, plain text for Claude.
Rules can only make limits stricter: they never reach the permission engine, which
reads apps.toml alone, so a rule saying "you may delete" changes nothing.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from linux_jarvis.errors import JarvisError
from linux_jarvis.i18n import t
from linux_jarvis.paths import Paths
from linux_jarvis.policy.types import AskChannel, Question

from . import strings as _strings  # noqa: F401  (registers the catalog)

#: shortcut: each file is cut at 16 KB so a pasted document cannot fill the context;
#: evolve to a warning in jarvis doctor if users hit it.
MAX_FILE = 16_000
MAX_RULE = 500
SAFE_NAME = re.compile(r"^[a-z0-9][a-z0-9._-]{0,80}$")
#: The comment ``jarvis rules`` puts in a new rules.md; not a rule.
PLACEHOLDER = re.compile(r"^#\s*Your rules\..*$", re.MULTILINE)


def _read(path: Path) -> str:
    try:
        with path.open(encoding="utf-8", errors="replace") as fh:
            text = fh.read(MAX_FILE)
    except (FileNotFoundError, IsADirectoryError, PermissionError):
        return ""
    return PLACEHOLDER.sub("", text).strip()


def candidates(*, app: str | None, site: str | None, servers: list[str]) -> list[str]:
    """File names to look for, most specific first, without repeats."""
    names: list[str] = []
    if app:
        a = app.lower().removesuffix(".desktop")
        names += [a, a.rsplit(".", 1)[-1]]
    if site:
        s = site.lower().removeprefix("www.")
        names += [s, s.split(".", 1)[0]]
    names += [s.lower() for s in servers]
    out: list[str] = []
    for n in names:
        if n and SAFE_NAME.match(n) and n not in out and n not in (".", ".."):
            out.append(n)
    return out


def rules_for(paths: Paths, *, app: str | None, site: str | None, servers: list[str]) -> str:
    """rules.md plus the matching rules/<name>.md, as one block for the request context."""
    parts: list[str] = []
    general = _read(paths.rules_file)
    if general:
        parts.append(general)
    for name in candidates(app=app, site=site, servers=servers):
        path = paths.rules_dir / f"{name}.md"
        if path.resolve().parent != paths.rules_dir.resolve():
            continue
        text = _read(path)
        if text:
            parts.append(f"{t('mcp.rules.for', target=name, file=f'rules/{name}.md')}\n{text}")
    if not parts:
        return ""
    return t("mcp.rules.header") + "\n\n" + "\n\n".join(parts)


def rule_file(paths: Paths, target: str | None) -> Path:
    """rules.md, or rules/<target>.md for one app, site or server."""
    if not target:
        return paths.rules_file
    names = candidates(app=None, site=None, servers=[target])
    if not names:
        raise JarvisError(t("mcp.err.bad_rule.what", max=MAX_RULE), t("mcp.err.bad_rule.fix"), code="mcp_bad_rule")
    return paths.rules_dir / f"{names[0]}.md"


async def create_rule(paths: Paths, text: str, ask: AskChannel, *, target: str | None = None) -> bool:
    """Voice "Jarvis, cria uma regra: ..." (plan 996-997): show the rule, write it after a yes.

    Returns True when it was saved. The rule is appended as one ``- `` line.
    """
    rule = " ".join(text.split())
    if not rule or len(rule) > MAX_RULE:
        raise JarvisError(t("mcp.err.bad_rule.what", max=MAX_RULE), t("mcp.err.bad_rule.fix"), code="mcp_bad_rule")
    path = rule_file(paths, target)
    shown = path.relative_to(paths.config_dir) if path.is_relative_to(paths.config_dir) else path
    answer = await ask.ask(
        Question(
            t("mcp.rule.ask"),
            {t("mcp.rule.field.rule"): rule, t("mcp.rule.field.file"): str(shown)},
        )
    )
    if not answer.yes:
        return False
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as fh:
        if fh.tell() > 0 and not path.read_bytes().endswith(b"\n"):
            fh.write("\n")
        fh.write(f"- {rule}\n")
    return True
