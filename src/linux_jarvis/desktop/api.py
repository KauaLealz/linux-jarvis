"""Contract of the desktop backend: read and use apps (K10, K11, K12).

Implemented by the desktop module (owner: desktop) and registered with
``ctx.backends.register("desktop", impl)``. Only ``linux_jarvis.tools`` calls it, after
policy. Plan: lines 1951-2018 (atspi, portal, Window Calls, image) and 1794-1821
(numbered list, steps).

Owner of this file: foundation (K02). Shared contract.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol, runtime_checkable

from linux_jarvis import errors
from linux_jarvis.core.events import CancelToken
from linux_jarvis.integrations.vault.api import Credentials
from linux_jarvis.policy.types import Category

#: Step kinds accepted by ``act`` (plan 1820): click, fill (+text), keys, scroll, drag,
#: wait, login, at (click by position on an image), password ("copy", "generate" or
#: "save" with the vault for the tab's site, S2: nothing spoken, shown or sent).
STEP_KINDS: tuple[str, ...] = ("click", "fill", "keys", "scroll", "drag", "wait", "login", "at", "password")


@dataclass(frozen=True)
class WindowInfo:
    """Window metadata only (Window Calls + Atspi app). Never content."""

    id: str
    app: str  # desktop-file id ("firefox", "org.gnome.Ptyxis")
    title: str
    pid: int | None = None
    focused: bool = False
    private: bool = False  # private/incognito browser window: always out (plan 332)
    terminal: bool = False  # act refuses clicks and keys in terminals (plan 1913)


@dataclass(frozen=True)
class OpenTarget:
    """What ``open`` will open, resolved before policy."""

    kind: Literal["app", "url", "file", "folder"]
    app: str | None  # desktop-file id that will show it
    site: str | None = None  # host for URLs
    summary: str = ""
    args: tuple[str, ...] = ()  # the command line ``open`` runs, so another process can replay it


@dataclass(frozen=True)
class Snapshot:
    """Numbered visible elements of a window (or an image of it)."""

    window: WindowInfo
    text: str  # "window: Firefox | ...\n[129] checkbox ... \n... 23 more. Use find to filter."
    count: int = 0
    more: int = 0
    image_path: str | None = None  # set when look(image=True)


@dataclass(frozen=True)
class ActPlan:
    """Category of an ``act`` call, from the elements the steps touch (button names in pt/en,
    Enter in a message field, password/card fields...)."""

    category: Category
    summary: str
    fields: Mapping[str, str] = field(default_factory=dict)
    per_step: tuple[Category, ...] = ()
    has_login: bool = False


@dataclass(frozen=True)
class StepResult:
    index: int
    ok: bool
    text: str


@dataclass(frozen=True)
class ActResult:
    steps: tuple[StepResult, ...]
    changed: str = ""  # what changed in the window
    snapshot: Snapshot | None = None  # new numbered list when the window changed
    undo: Mapping[str, Any] | None = None


@runtime_checkable
class DesktopBackend(Protocol):
    async def window(self, ref: str | None) -> WindowInfo:
        """Resolve a window by id or title fragment; None = active window. Metadata only."""
        ...

    async def resolve_open(self, target: str, app: str | None) -> OpenTarget:
        """Which app/site ``open(target, app)`` would use. No side effects."""
        ...

    async def open(self, target: OpenTarget, *, cancel: CancelToken) -> Snapshot: ...

    async def look(self, window: WindowInfo, *, find: str | None, image: bool, cancel: CancelToken) -> Snapshot: ...

    async def plan_act(self, window: WindowInfo, steps: Sequence[Mapping[str, Any]]) -> ActPlan:
        """Classify the steps against the current numbered list. No side effects."""
        ...

    async def act(
        self,
        window: WindowInfo,
        steps: Sequence[Mapping[str, Any]],
        *,
        credentials: Credentials | None,
        cancel: CancelToken,
    ) -> ActResult:
        """Run steps, stop at the first failure. ``credentials`` only for a login step."""
        ...


class NotBuiltDesktop:
    def _nb(self) -> errors.JarvisError:
        return errors.not_built("feature.desktop")

    async def window(self, ref: str | None) -> WindowInfo:
        raise self._nb()

    async def resolve_open(self, target: str, app: str | None) -> OpenTarget:
        raise self._nb()

    async def open(self, target: OpenTarget, *, cancel: CancelToken) -> Snapshot:
        raise self._nb()

    async def look(self, window: WindowInfo, *, find: str | None, image: bool, cancel: CancelToken) -> Snapshot:
        raise self._nb()

    async def plan_act(self, window: WindowInfo, steps: Sequence[Mapping[str, Any]]) -> ActPlan:
        raise self._nb()

    async def act(
        self,
        window: WindowInfo,
        steps: Sequence[Mapping[str, Any]],
        *,
        credentials: Credentials | None,
        cancel: CancelToken,
    ) -> ActResult:
        raise self._nb()
