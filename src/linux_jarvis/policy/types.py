"""The permission engine contract (plan lines 1827-1950; product 313-391).

Every tool builds an ``Action`` and awaits ``PolicyEngine.authorize(action, ctx)``
before touching the system; it then reports what happened with ``record``. The
decision table itself lives in policy (K04); this file only fixes the vocabulary.

Besides the ``PolicyEngine`` base, the real engine offers two protocols the stub does
not: ``PolicyQueries`` (read the mode and an app's permission, no side effects) and
``PolicyControls`` (change the mode or an app, one yes for a list). Check with
``isinstance(ctx.policy, PolicyQueries)``; False means policy is not running.

Enum values match the SQL CHECKs in memory/schema.sql (a test enforces it).
Owner: foundation (K02). Shared contract: do not edit; ask for a change.
"""

from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import Any, Protocol, runtime_checkable

from linux_jarvis.core.events import CancelToken
from linux_jarvis.protocol import PeerInfo


class Mode(StrEnum):
    """How much Jarvis does without asking, for all apps (plan 337-378)."""

    CAREFUL = "careful"
    BALANCED = "balanced"
    AUTO = "auto"


class AppPermission(StrEnum):
    """What one app or site allows (apps.toml)."""

    ALLOWED = "allowed"  # look on its own and use
    ON_REQUEST = "on_request"  # read and use inside your request; never proactive
    BLOCKED = "blocked"  # nothing until you change it


class Category(StrEnum):
    """Action categories, from least to most strict. When in doubt, the stricter one wins."""

    READ = "read"
    OPEN = "open"
    EDIT = "edit"
    SEND_CHANGE = "send_change"
    LOGIN = "login"
    SENSITIVE = "sensitive"
    USER_ONLY = "user_only"

    @property
    def rank(self) -> int:
        return _CATEGORY_ORDER.index(self)


_CATEGORY_ORDER: tuple[Category, ...] = tuple(Category)


def strictest(*categories: Category) -> Category:
    """The strictest of the given categories (READ when none)."""
    return max(categories, key=lambda c: c.rank, default=Category.READ)


class Origin(StrEnum):
    """Where a request came from (turns.origin)."""

    VOICE = "voice"
    CLI = "cli"
    OFFER = "offer"  # an accepted proactive offer
    SCHEDULE = "schedule"  # a reminder or routine running on time


class Decision(StrEnum):
    """How an action was decided (actions.decision)."""

    AUTO = "auto"  # allowed by mode and app permission
    COUNTDOWN = "countdown"  # auto mode: announced, ran after 10 s without a cancel
    ASKED = "asked"  # the user was asked (see Verdict.allowed for the answer)
    REFUSED = "refused"  # refused by a rule, a blocked app, a "no" or a timeout
    USER_ONLY = "user_only"  # only the user may do this (pay, sudo, master password...)


@dataclass(frozen=True)
class Action:
    """One thing a tool is about to do, described with the real data the user will see."""

    tool: str  # "run", "act", "open", ...
    category: Category  # proposed by the tool/backend; the engine may only make it stricter
    summary: str  # one line: "send the e-mail to ana@example.com"
    app: str | None = None  # desktop-file id of the target app ("firefox", "org.gnome.Nautilus")
    site: str | None = None  # host of the browser tab ("mail.google.com")
    window: str | None = None  # window id the action targets
    fields: Mapping[str, str] = field(default_factory=dict)  # real fields shown in the question
    external_text: bool = False  # the conversation has read text written by someone else
    proactive: bool = False  # issued by the proactive look: never allowed to act
    undo: Mapping[str, Any] | None = None  # how to undo (copy path, old value...), when known before
    #: Extras for the table, never shown. Known keys: "approved" (token from
    #: ``approve_list``; ``tools.runtime.approving`` sets it), "private" (the window is a
    #: private browser window), "touches" (paths a command writes), "server" (MCP server).
    details: Mapping[str, Any] = field(default_factory=dict)

    def stricter(self, category: Category) -> Action:
        """Copy with ``category`` if it is stricter than the current one."""
        return replace(self, category=strictest(self.category, category))


@dataclass(frozen=True)
class Verdict:
    allowed: bool
    decision: Decision
    decided_by: str  # "mode:balanced", "app:blocked", "user", "rule:<name>", "timeout", "stub"
    reason: str = ""  # one line for Claude when not allowed ("WhatsApp is blocked")
    category: Category | None = None  # final category after the engine tightened it

    def __post_init__(self) -> None:
        if self.decision in (Decision.REFUSED, Decision.USER_ONLY) and self.allowed:
            raise ValueError(f"a {self.decision} verdict cannot allow the action")


@dataclass(frozen=True)
class Question:
    """A question shown where the request was born (terminal or notification)."""

    title: str  # "Send this e-mail?"
    fields: Mapping[str, str] = field(default_factory=dict)  # {"To": "...", "Subject": "..."}
    options: tuple[str, ...] = ("yes", "no")  # first = affirmative
    timeout: float = 60.0  # no answer in time = "no"
    urgent: bool = False  # new-app question: urgent notification with all buttons


@dataclass(frozen=True)
class Answer:
    value: str
    timed_out: bool = False

    @property
    def yes(self) -> bool:
        return self.value == "yes"


NO_ANSWER = Answer("no", timed_out=True)


class AskChannel(ABC):
    """How a question reaches the user where the request originated.

    Implementations: the socket reply of a CLI request (server.ReplyAskChannel), a
    notification with buttons for voice/schedule/offer requests (owner: voice/setup).
    Must return ``NO_ANSWER`` after ``question.timeout`` seconds, never raise for it.
    """

    @abstractmethod
    async def ask(self, question: Question) -> Answer: ...


class NoAskChannel(AskChannel):
    """Nobody to ask (e.g. headless): every question is a "no"."""

    async def ask(self, question: Question) -> Answer:
        return NO_ANSWER


@dataclass
class RequestContext:
    """The request an action belongs to. Mutable on purpose: core flips ``external_text``
    as soon as Claude receives text written by someone else (page, e-mail, transcript),
    and it stays on until the conversation restarts (plan 1894-1896)."""

    origin: Origin
    ask: AskChannel = field(default_factory=NoAskChannel)
    turn_id: int | None = None
    cancel: CancelToken = field(default_factory=CancelToken)
    peer: PeerInfo | None = None  # set for CLI requests
    external_text: bool = False
    proactive: bool = False  # the proactive look reading the screen: never allowed to act
    tty: bool = False
    language: str = ""

    def __post_init__(self) -> None:
        # Callers may pass the plain value ("voice"); an unknown one fails here, loudly.
        self.origin = Origin(self.origin)


@dataclass(frozen=True)
class Outcome:
    """What happened after an allowed action ran."""

    ok: bool
    summary: str = ""  # what changed, for the log ("filled 3 fields")
    undo: Mapping[str, Any] | None = None  # how to undo it; None = cannot (sent messages)


class PolicyEngine(ABC):
    """The permission engine. The real one lives in linux_jarvis.policy (K04)."""

    @abstractmethod
    async def authorize(self, action: Action, ctx: RequestContext) -> Verdict:
        """Decide; may ask the user through ``ctx.ask`` or run a countdown. Never raises
        for a refusal: returns a Verdict with ``allowed=False`` and a one-line reason."""

    @abstractmethod
    async def record(self, action: Action, verdict: Verdict, outcome: Outcome | None, ctx: RequestContext) -> None:
        """Log the action (actions table) with who decided; keep the undo payload.
        ``outcome`` is None for refused actions."""


@runtime_checkable
class PolicyQueries(Protocol):
    """Reads of the in-memory apps.toml. No side effects: no question, no new-app
    record, no log line. Implemented by the real engine only."""

    @property
    def mode(self) -> Mode: ...

    @property
    def mode_until(self) -> float | None:
        """When a timed mode ends (epoch seconds); None when the mode has no deadline."""
        ...

    def app_permission(self, app: str | None, site: str | None = None) -> AppPermission | None:
        """The strictest entry for ``app`` and for ``site`` (the most specific ``[sites]``
        key that covers the host). None when neither has an entry: a new app."""
        ...


@runtime_checkable
class PolicyControls(Protocol):
    """Changes that need the user. Implemented by the real engine only."""

    async def change_mode(
        self, mode: Mode, *, seconds: float | None = None, peer: PeerInfo | None = None
    ) -> dict[str, Any]:
        """Tighten at once; a looser mode (or a later deadline) waits for a click on a
        notification. Returns ``{"message", "mode", "until"|"pending"}``. Raises
        ``JarvisError`` when ``peer.from_jarvis`` asks to loosen."""
        ...

    async def change_app(
        self,
        name: str,
        permission: AppPermission | None,
        *,
        site: bool = False,
        peer: PeerInfo | None = None,
        clicked: bool = False,
    ) -> dict[str, Any]:
        """One app (or site) in apps.toml; ``None`` removes it (new again). ``clicked=True``
        only for an in-process notification click (never from the socket)."""
        ...

    async def approve_list(
        self, title: str, items: Sequence[Action], ctx: RequestContext, *, meeting: bool = False
    ) -> str | None:
        """One yes for a list of steps shown together (plan 1110-1111). Returns a token for
        ``Action.details["approved"]`` (see ``tools.runtime.approving``), None for a no.
        Only ``meeting=True`` also covers text written by someone else (plan 1107-1108)."""
        ...


class StubPolicy(PolicyEngine):
    """Deny-by-default stand-in used until the policy subsystem installs the real engine.

    ``StubPolicy(allow={Category.READ})`` allows those categories (tests only).
    Records are kept in memory in ``self.records``. It is neither ``PolicyQueries`` nor
    ``PolicyControls``: callers treat that as "policy is not running" (new app, no mode
    change, no list grant).
    """

    def __init__(self, allow: frozenset[Category] | set[Category] = frozenset()) -> None:
        self.allow = frozenset(allow)
        self.records: list[tuple[Action, Verdict, Outcome | None]] = []
        self.calls: list[Action] = []
        self._lock = asyncio.Lock()

    async def authorize(self, action: Action, ctx: RequestContext) -> Verdict:
        self.calls.append(action)
        if action.category in self.allow and not action.proactive:
            return Verdict(True, Decision.AUTO, "stub", category=action.category)
        return Verdict(
            False,
            Decision.REFUSED,
            "stub",
            reason="permissions are not set up yet, so nothing is allowed",
            category=action.category,
        )

    async def record(self, action: Action, verdict: Verdict, outcome: Outcome | None, ctx: RequestContext) -> None:
        async with self._lock:
            self.records.append((action, verdict, outcome))
