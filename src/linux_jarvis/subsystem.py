"""The subsystem lifecycle and the daemon context every module receives.

Each module provides ``<module>/service.py`` with ``def create() -> Subsystem``. The
daemon imports them from a fixed list (``daemon.SUBSYSTEMS``), starts them in order
and keeps running when one fails or is not built yet (plan B principle, line 1426).

In ``start(ctx)`` a subsystem typically:

* registers socket commands:    ``ctx.commands.add("listen", self.on_listen)``
* registers its backend:        ``ctx.backends.register("capture", CaptureImpl(...))``
* installs engines:             ``ctx.set_policy(engine)``, ``ctx.set_request_provider(fn)``
* installs a question channel:  ``ctx.set_ask_channel(Origin.VOICE, factory)``
* subscribes to events:         ``ctx.bus.subscribe(StopRequested, self.on_stop)``

``status()`` feeds ``jarvis status`` through fixed rows (``STATUS_ROWS``);
``doctor_check()`` feeds ``jarvis doctor``. Both must be fast and never raise.

Owner: foundation (K02). Shared contract.
"""

from __future__ import annotations

import time
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING

from linux_jarvis.policy.types import AskChannel, NoAskChannel, Origin, PolicyEngine, RequestContext, StubPolicy

if TYPE_CHECKING:
    from linux_jarvis.config import Config
    from linux_jarvis.core.events import EventBus, GLibLoop, ThreadLoop
    from linux_jarvis.paths import Paths
    from linux_jarvis.server import CommandRegistry
    from linux_jarvis.tools.backends import Backends


class Level(StrEnum):
    OK = "ok"
    WARN = "warn"
    ERROR = "error"
    OFF = "off"


#: Rows of the status screen, in display order (plan 498-509). Each subsystem fills
#: the rows it owns: policy -> mode, waiting; voice -> microphone; watch -> watch;
#: capture -> listening; core -> claude; integrations.mcp -> mcps; schedule -> reminders.
STATUS_ROWS: tuple[str, ...] = (
    "mode",
    "microphone",
    "watch",
    "listening",
    "claude",
    "mcps",
    "reminders",
    "waiting",
)

#: Counters for the "Today:" footer. Owners: core -> requests, watch -> offers,
#: policy -> refused.
TODAY_COUNTERS: tuple[str, ...] = ("requests", "offers", "refused")


@dataclass(frozen=True)
class StatusValue:
    """One status cell: plain text in the user's language plus a level (color + symbol)."""

    text: str
    level: Level = Level.OK


@dataclass(frozen=True)
class SubsystemStatus:
    level: Level = Level.OK
    summary: str = ""  # one line for problems ("microphone missing")
    rows: Mapping[str, StatusValue] = field(default_factory=dict)  # keys from STATUS_ROWS
    today: Mapping[str, int] = field(default_factory=dict)  # keys from TODAY_COUNTERS


@dataclass(frozen=True)
class DoctorCheck:
    """One line of ``jarvis doctor``: what was checked, the result and the fix."""

    name: str  # "Window Calls extension"
    ok: bool
    detail: str = ""  # "Without it, Jarvis cannot switch windows."
    fix: str = ""  # "Turn it on now?" or a command
    fixable: bool = False  # Subsystem.fix(name) can repair it


class Subsystem(ABC):
    """One module's lifecycle inside the daemon."""

    #: Stable id, e.g. "policy", "voice", "integrations.mcp".
    name: str = ""

    @abstractmethod
    async def start(self, ctx: DaemonContext) -> None:
        """Start; raise (anything) to be reported as failed. Must not block the loop."""

    async def stop(self) -> None:  # noqa: B027 - optional hook
        """Release resources. Called in reverse start order on shutdown."""

    def status(self) -> SubsystemStatus:
        return SubsystemStatus()

    async def doctor_check(self) -> list[DoctorCheck]:
        return []

    async def fix(self, check: str) -> DoctorCheck:
        """Repair one fixable check (``jarvis doctor`` asks the user first)."""
        return DoctorCheck(check, False, "no automatic fix")


class SubsystemState(StrEnum):
    NOT_BUILT = "not_built"  # service module missing
    STARTING = "starting"
    RUNNING = "running"
    FAILED = "failed"
    STOPPED = "stopped"


@dataclass
class SubsystemRecord:
    """What the daemon knows about one entry of the import list."""

    name: str
    module: str
    state: SubsystemState
    error: str = ""
    instance: Subsystem | None = None


def _no_request() -> RequestContext | None:
    return None


#: Builds the question channel for one request (voice/schedule/offer origins).
AskChannelFactory = Callable[[RequestContext], AskChannel]


@dataclass
class DaemonContext:
    """Shared services handed to every subsystem's ``start``."""

    paths: Paths
    config: Config
    bus: EventBus
    commands: CommandRegistry
    glib: GLibLoop
    audio_loop: ThreadLoop
    backends: Backends
    policy: PolicyEngine = field(default_factory=StubPolicy)
    started_at: float = field(default_factory=time.time)
    subsystems: dict[str, SubsystemRecord] = field(default_factory=dict)
    _request_provider: Callable[[], RequestContext | None] = _no_request
    _ask_channels: dict[Origin, AskChannelFactory] = field(default_factory=dict)

    def set_policy(self, engine: PolicyEngine) -> None:
        """Installed by the policy subsystem; tools read ``ctx.policy`` on every call."""
        self.policy = engine

    def set_request_provider(self, provider: Callable[[], RequestContext | None]) -> None:
        """Installed by core: returns the request currently running (one at a time)."""
        self._request_provider = provider

    def current_request(self) -> RequestContext | None:
        return self._request_provider()

    def set_ask_channel(self, origin: Origin, factory: AskChannelFactory) -> None:
        """How questions of requests born from ``origin`` reach the user: a notification
        with buttons, "sim"/"não" said aloud (plan I5; owners voice and setup). CLI
        requests always ask in their own terminal (``server.ReplyAskChannel``)."""
        self._ask_channels[Origin(origin)] = factory

    def ask_channel(self, req: RequestContext) -> AskChannel:
        """The channel core gives ``req``: the one installed for its origin, else
        ``NoAskChannel`` (every question is a "no")."""
        factory = self._ask_channels.get(req.origin)
        return factory(req) if factory is not None else NoAskChannel()
