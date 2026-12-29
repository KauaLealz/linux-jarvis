"""Contract of the shell backend: ``run``, visible terminals, Claude Code (K06).

Implemented by the shell module (owner: shell) and registered in ``start`` with
``ctx.backends.register("shell", impl)``. Only ``linux_jarvis.tools`` calls it, and
always after policy (plan 1583). Plan: lines 2019-2084.

Owner of this file: foundation (K02). Shared contract.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Literal, Protocol, runtime_checkable

from linux_jarvis import errors
from linux_jarvis.core.events import CancelToken
from linux_jarvis.policy.types import Category

TerminalAction = Literal["open", "send", "read", "close", "list"]


class TerminalState(StrEnum):
    IDLE = "idle"  # parado
    RUNNING = "running"  # rodando
    ASKING = "asking"  # perguntando (waiting for input)
    EXITED = "exited"  # encerrado


@dataclass(frozen=True)
class CommandPlan:
    """How a command will run, decided before policy sees it."""

    command: str  # final command line (``rm`` is rewritten to ``gio trash``)
    category: Category  # from the command lists (read in the sandbox; edit/send_change/...)
    sandboxed: bool  # True: bwrap read-only box, no network (``changes`` false)
    note: str = ""  # told to Claude and the user ("rm replaced by gio trash")
    touches: tuple[str, ...] = ()  # paths it writes, when known (autostart files -> sensitive)


@dataclass(frozen=True)
class CommandOutput:
    exit_code: int | None  # None when killed by cancel or timeout
    output: str  # stdout+stderr interleaved; tools/result.py shortens long text
    timed_out: bool = False
    cancelled: bool = False
    undo: Mapping[str, Any] | None = None  # e.g. {"restore": "/state/undo/123", "to": "/home/x/file"}


@dataclass(frozen=True)
class TerminalView:
    id: str
    state: TerminalState
    screen: str  # visible text of the pane
    title: str = ""
    cwd: str | None = None


@runtime_checkable
class ShellBackend(Protocol):
    def classify(self, command: str, *, changes: bool, cwd: str | None) -> CommandPlan:
        """Category and final form of a command. Pure: no side effects."""
        ...

    async def run(self, plan: CommandPlan, *, cwd: str | None, timeout: float, cancel: CancelToken) -> CommandOutput:
        """Run a classified command (in the box unless ``plan.sandboxed`` is False)."""
        ...

    async def terminal(
        self,
        action: TerminalAction,
        *,
        id: str | None,
        command: str | None,
        cwd: str | None,
        cancel: CancelToken,
    ) -> TerminalView | list[TerminalView]:
        """Open/send/read/close/list visible tmux terminals (``list`` returns a list)."""
        ...


class NotBuiltShell:
    """Placeholder until the shell module registers its backend."""

    def _nb(self) -> errors.JarvisError:
        return errors.not_built("feature.shell")

    def classify(self, command: str, *, changes: bool, cwd: str | None) -> CommandPlan:
        raise self._nb()

    async def run(self, plan: CommandPlan, *, cwd: str | None, timeout: float, cancel: CancelToken) -> CommandOutput:
        raise self._nb()

    async def terminal(
        self,
        action: TerminalAction,
        *,
        id: str | None,
        command: str | None,
        cwd: str | None,
        cancel: CancelToken,
    ) -> TerminalView | list[TerminalView]:
        raise self._nb()
