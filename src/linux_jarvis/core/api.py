"""Contract of the brain: how other modules reach Claude through core (K03).

Registered by core with ``ctx.backends.register("brain", impl)``. Other subsystems never
open ACP sessions themselves:

- watch (K23) calls ``oneshot(kind="look", model="haiku")``: new session, no tools,
  ``persistSession: false`` and ``session/close`` at the end (plan 1672-1702, 2289-2290);
- memory review (K26) calls ``oneshot(kind="review", tools="memory")``;
- capture (K21) calls ``oneshot(kind="summary")`` for summary, decisions and tasks, then
  ``submit(approved=token)`` when the user accepts saving them;
- schedule (K09, K30) runs every due reminder and accepted offers run with ``submit`` and
  origin schedule/offer, so the request goes through the conversation session with every
  check (plan 1058-1060).

``origin`` may be the plain value ("voice"): ``RequestContext`` converts it. The question
channel of a non-CLI request comes from ``DaemonContext.ask_channel`` (voice/setup
register it per origin).

Owner of this file: foundation (shared contract). Core implements it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal, Protocol, runtime_checkable

from linux_jarvis import errors
from linux_jarvis.policy.types import Category, Origin

OneshotKind = Literal["look", "review", "summary"]
ModelTier = Literal["default", "quick", "deep"]  # config [claude]: sonnet / haiku / opus


@dataclass(frozen=True)
class Quota:
    used_percent: float | None  # highest meter of the plan pool, 0-100; None when unknown
    resets_at: str | None  # ISO 8601


@dataclass(frozen=True)
class ToolOutcome:
    """One tool step of a turn, as policy recorded it."""

    tool: str  # "run", "act", "mcp", ...
    server: str | None  # the MCP server for tool "mcp"
    category: Category
    ok: bool


@dataclass(frozen=True)
class TurnResult:
    turn_id: int | None
    state: Literal["done", "cancelled", "failed"]
    answer: str = ""  # spoken text, without <show> blocks
    shown: list[str] = field(default_factory=list)  # contents of <show>...</show>
    outcomes: list[ToolOutcome] = field(default_factory=list)  # the steps, in order


@runtime_checkable
class BrainBackend(Protocol):
    async def oneshot(
        self,
        *,
        kind: OneshotKind,
        system: str,
        text: str,
        model: ModelTier = "quick",
        tools: Literal["none", "memory"] = "none",
    ) -> str:
        """Run one prompt in a throwaway session and return the full answer text."""
        ...

    async def submit(
        self,
        text: str,
        *,
        origin: Origin,
        accepted_offer: str | None = None,
        extra_context: str = "",
        language: str = "",
        approved: str | None = None,
        external_text: bool = False,
    ) -> TurnResult:
        """Run a normal request (one at a time; waits for the current one). Raises
        JarvisError when it fails (logged out, quota, Claude silent).

        ``language``: "pt" or "en" when known (voice heard it); the answer follows it.
        ``approved``: a token from ``policy.approve_list``; the turn's tool calls run
        under ``tools.runtime.approving(token)``. Never put it in prompt text.
        ``external_text``: the request comes from someone else's text (a reminder added while
        the mark was on): the mark is on from the start (plan 1105-1109)."""
        ...

    def quota(self) -> Quota: ...


class NotBuiltBrain:
    def _nb(self) -> errors.JarvisError:
        return errors.not_built("feature.brain")

    async def oneshot(
        self,
        *,
        kind: OneshotKind,
        system: str,
        text: str,
        model: ModelTier = "quick",
        tools: Literal["none", "memory"] = "none",
    ) -> str:
        raise self._nb()

    async def submit(
        self,
        text: str,
        *,
        origin: Origin,
        accepted_offer: str | None = None,
        extra_context: str = "",
        language: str = "",
        approved: str | None = None,
        external_text: bool = False,
    ) -> TurnResult:
        raise self._nb()

    def quota(self) -> Quota:
        return Quota(None, None)
