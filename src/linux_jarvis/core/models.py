"""Which model answers, and what the plan quota changes (plan 1685-1689, 1726-1744).

* default (config ``claude.default``, sonnet) for every request;
* deep (``claude.deep``, opus) when the user asks for it, or after two failures in the same
  task. The switch happens between turns, never inside one: a new model rereads the whole
  conversation;
* quick (``claude.quick``, haiku) for simple requests while the plan is 80% to 95% used.

Pure logic, no I/O. Owner: core (K03).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from linux_jarvis.core.api import ModelTier, Quota

QUOTA_SLOW = 80.0  # look every 5 minutes, simple requests on the quick model
QUOTA_OFF = 95.0  # look off; say when the quota comes back
FAILURES_FOR_DEEP = 2

# An explicit request for the model ("use opus", "usa o Opus", "modelo opus", "with opus"),
# not any "opus" ("toca Magnum Opus").
_ASKS_DEEP = re.compile(
    r"\b(?:use|usa|usar|usando|using|with|com|modelo|model|no|pelo|switch to|troca para|muda para)"
    r"\s+(?:o\s+|the\s+)?opus\b|\bopus\s+(?:model|5\S*)\b",
    re.IGNORECASE,
)
# Requests that point at the screen ("que erro é esse?", "what's this?") need the window
# text, so they are never "simple".
_POINTS_AT_SCREEN = re.compile(
    r"\b(tela|screen|janela|window|isso aqui|esse erro|este erro|essa mensagem|essa página|"
    r"this error|this message|this page|what'?s this|o que é isso|o que e isso)\b",
    re.IGNORECASE,
)
SIMPLE_MAX_WORDS = 12


def points_at_screen(text: str) -> bool:
    return bool(_POINTS_AT_SCREEN.search(text))


def is_simple(text: str) -> bool:
    """shortcut: a word-count heuristic (short, no screen, no "and then"). Evolve with the
    proof tasks' data, or let the quick model hand over when it needs tools."""
    words = text.split()
    if len(words) > SIMPLE_MAX_WORDS or points_at_screen(text):
        return False
    return not re.search(r"\b(e depois|and then|depois|then)\b", text, re.IGNORECASE)


@dataclass
class Choice:
    tier: ModelTier
    reason: str  # "default", "asked", "failures", "quota"


class ModelChooser:
    """Tracks failures of the current task and picks the tier of the next turn."""

    def __init__(self) -> None:
        self.task_failures = 0

    def choose(self, text: str, quota: Quota) -> Choice:
        if _ASKS_DEEP.search(text):
            return Choice("deep", "asked")
        if self.task_failures >= FAILURES_FOR_DEEP:
            return Choice("deep", "failures")
        used = quota.used_percent
        if used is not None and used >= QUOTA_SLOW and is_simple(text):
            return Choice("quick", "quota")
        return Choice("default", "default")

    def finished(self, *, failed: bool) -> None:
        """A turn ended. A turn that ends well ends the task; failed turns add up until one
        ends well. A tool that failed inside a turn Claude finished does not count: Claude
        recovered, and the next request may be another task.

        shortcut: "the same task" = consecutive turns until one ends well. Evolve when
        turns carry a task id (e.g. from recipes or the user's follow-up)."""
        self.task_failures = self.task_failures + 1 if failed else 0


def alias_for(tier: ModelTier, claude_cfg: dict[str, Any]) -> str:
    key = {"default": "default", "quick": "quick", "deep": "deep"}[tier]
    fallback = {"default": "sonnet", "quick": "haiku", "deep": "opus"}[tier]
    value = claude_cfg.get(key)
    return value if isinstance(value, str) and value else fallback


def quota_from_pools(pools: list[Any]) -> Quota | None:
    """Highest meter of the plan pool (docs/dev/libraries-claude.md, section 4)."""
    plan = next((p for p in pools if getattr(p, "pool_id", "") == "plan"), None)
    if plan is None:
        plan = pools[0] if pools else None
    if plan is None:
        return None
    meters = [m for m in (getattr(plan, "meters", None) or []) if getattr(m, "used_percent", None) is not None]
    if not meters:
        return None
    top = max(meters, key=lambda m: m.used_percent)
    resets: datetime | None = getattr(top, "resets_at", None)
    return Quota(float(top.used_percent), resets.isoformat() if resets else None)


def quota_level(quota: Quota) -> str:
    """ "ok", "slow" (80-95%) or "off" (over 95%)."""
    used = quota.used_percent
    if used is None or used < QUOTA_SLOW:
        return "ok"
    return "slow" if used <= QUOTA_OFF else "off"
