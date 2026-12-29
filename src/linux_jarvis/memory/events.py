"""Events the memory module posts on the bus (subclasses of core.events.Event).

Owner: memory (K24-K26). Consumers (tray, voice, watch) may subscribe to them.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from linux_jarvis.core.events import Event


@dataclass(frozen=True, kw_only=True)
class ToolCalled(Event):
    """Claude called one of the 11 tools (in-process calls from recipes, direct commands
    and schedule are not posted). Memory turns the calls of a turn that worked into a
    recipe (plan 912). Posted by ``core/bridge.py`` for each Jarvis tool call of a
    session; only memory reads it."""

    turn_id: int | None
    tool: str
    args: Mapping[str, Any] = field(default_factory=dict)
    ok: bool = False


@dataclass(frozen=True, kw_only=True)
class RecipeRepeated(Event):
    """A recipe ran for the third time: offer to schedule it (plan 937)."""

    name: str
    runs: int


@dataclass(frozen=True, kw_only=True)
class RecipeLearned(Event):
    """ "aprende isso" ended: the task the user did became a recipe (plan 917-918)."""

    name: str
    steps: int


@dataclass(frozen=True, kw_only=True)
class MemoryReviewed(Event):
    """The post-conversation review applied ``changes`` edits (0 = nothing worth saving)."""

    turns: int
    changes: int


@dataclass(frozen=True, kw_only=True)
class WeeklySummaryReady(Event):
    """Once a week: what memory learned, each change with its undo number (M6)."""

    text: str
    count: int


@dataclass(frozen=True, kw_only=True)
class MemoryForgotten(Event):
    """The user forgot an item (M1): every copy is gone. The live conversation saw it, so
    core closes it and opens a new one without a recap of earlier turns."""

    item_id: str  # "" when items were removed in ``jarvis memory`` or in the file by hand
    kind: str
