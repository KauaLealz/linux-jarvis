"""Contract of the memory backend: items and recipes (K07, K24, K25).

Registered with ``ctx.backends.register("memory", impl)`` and
``ctx.backends.register("recipes", store)``. Plan: lines 2301-2423 and 856-953.
Owner of this file: foundation (K02). Shared contract.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol, runtime_checkable

from linux_jarvis import errors

#: kinds of memory items. "rule" is a new standing rule: it needs the user's yes.
MemoryKind = Literal["fact", "profile", "correction", "app", "rule"]
MEMORY_KINDS: tuple[str, ...] = ("fact", "profile", "correction", "app", "rule")


@dataclass(frozen=True)
class MemoryItem:
    id: str
    kind: str
    body: str
    about: str | None = None
    created: float = 0.0
    updated: float = 0.0
    source: str = ""  # "voice", "cli", "review", "file"
    path: str = ""  # file the item lives in


@dataclass(frozen=True)
class Recipe:
    """A routine that worked (memory/recipes/<name>.toml, plan 2377-2399)."""

    name: str
    steps: Sequence[Mapping[str, Mapping[str, Any]]]  # [{"open": {"target": "..."}}, ...]
    says: Sequence[str] = ()
    params: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    check: Mapping[str, Any] = field(default_factory=dict)
    runs: int = 0
    failures: int = 0  # two failures in a row retire it until it is redone

    @property
    def retired(self) -> bool:
        return self.failures >= 2


@runtime_checkable
class MemoryBackend(Protocol):
    async def remember(self, text: str, *, kind: str, about: str | None, source: str) -> MemoryItem:
        """Save or correct an item (filters secrets first; refuses passwords, codes...)."""
        ...

    async def recall(self, query: str, *, kind: str | None, limit: int) -> list[MemoryItem]: ...

    async def get(self, id: str) -> MemoryItem | None: ...

    async def forget(self, id: str) -> MemoryItem | None:
        """Remove an item; returns what was removed, None when the id does not exist."""
        ...

    async def context_block(self, request: str, *, app: str | None = None, names: Sequence[str] = ()) -> str:
        """The memory lines of the context block (plan 1706-1720): ``profile:``,
        ``memories:``, ``rules:``, ``recipes:``, ``learning:``, ``app notes:``, already
        within the limits (six items, 1200 characters, profile at most 1500). ``app`` is
        the active app id or site. "" when there is nothing to add."""
        ...


@runtime_checkable
class RecipeStore(Protocol):
    async def get(self, name: str) -> Recipe | None: ...

    async def list(self) -> list[Recipe]: ...

    async def save(self, recipe: Recipe) -> Recipe: ...

    async def delete(self, name: str) -> bool: ...

    async def record_run(self, name: str, *, ok: bool, ms: int, trips: int) -> Recipe: ...


class NotBuiltMemory:
    def _nb(self) -> errors.JarvisError:
        return errors.not_built("feature.memory")

    async def remember(self, text: str, *, kind: str, about: str | None, source: str) -> MemoryItem:
        raise self._nb()

    async def recall(self, query: str, *, kind: str | None, limit: int) -> list[MemoryItem]:
        raise self._nb()

    async def get(self, id: str) -> MemoryItem | None:
        raise self._nb()

    async def forget(self, id: str) -> MemoryItem | None:
        raise self._nb()

    async def context_block(self, request: str, *, app: str | None = None, names: Sequence[str] = ()) -> str:
        return ""  # no memory, no lines


class NotBuiltRecipes:
    def _nb(self) -> errors.JarvisError:
        return errors.not_built("feature.recipes")

    async def get(self, name: str) -> Recipe | None:
        raise self._nb()

    async def list(self) -> list[Recipe]:
        raise self._nb()

    async def save(self, recipe: Recipe) -> Recipe:
        raise self._nb()

    async def delete(self, name: str) -> bool:
        raise self._nb()

    async def record_run(self, name: str, *, ok: bool, ms: int, trips: int) -> Recipe:
        raise self._nb()
