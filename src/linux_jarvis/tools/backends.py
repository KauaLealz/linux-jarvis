"""Registry of the backends the tools call. Filled by subsystems, read only by tools/.

    ctx.backends.register("shell", MyShell())

Until a module registers, its slot holds a ``NotBuilt*`` stub that raises a
``JarvisError`` ("... is not part of this build yet"), which tools turn into
``ok: false``. Outside ``linux_jarvis.tools``, never read an acting slot
(``backends.desktop``, ``.shell``, ``.capture``, ``.vault``, ``.browser``):
tests/test_import_boundaries.py fails if you do.

Owner: foundation (K02). Shared contract.
"""

from __future__ import annotations

from typing import Any

from linux_jarvis.audio.api import CaptureBackend, NotBuiltCapture, NotBuiltTranscriber, Transcriber
from linux_jarvis.core.api import BrainBackend, NotBuiltBrain
from linux_jarvis.desktop.api import DesktopBackend, NotBuiltDesktop
from linux_jarvis.integrations.browser.api import BrowserBackend, NotBuiltBrowser
from linux_jarvis.integrations.mcp.api import McpBackend, NotBuiltMcp
from linux_jarvis.integrations.vault.api import (
    NotBuiltSecretFilter,
    NotBuiltVault,
    SecretFilter,
    VaultBackend,
)
from linux_jarvis.memory.api import MemoryBackend, NotBuiltMemory, NotBuiltRecipes, RecipeStore
from linux_jarvis.schedule.api import NotBuiltSchedule, ScheduleBackend
from linux_jarvis.shell.api import NotBuiltShell, ShellBackend

#: slot -> (protocol, stub factory)
SLOTS: dict[str, tuple[type, type]] = {
    "shell": (ShellBackend, NotBuiltShell),
    "desktop": (DesktopBackend, NotBuiltDesktop),
    "browser": (BrowserBackend, NotBuiltBrowser),
    "vault": (VaultBackend, NotBuiltVault),
    "secrets": (SecretFilter, NotBuiltSecretFilter),
    "memory": (MemoryBackend, NotBuiltMemory),
    "recipes": (RecipeStore, NotBuiltRecipes),
    "capture": (CaptureBackend, NotBuiltCapture),
    "schedule": (ScheduleBackend, NotBuiltSchedule),
    "brain": (BrainBackend, NotBuiltBrain),
    "mcp": (McpBackend, NotBuiltMcp),
    "stt": (Transcriber, NotBuiltTranscriber),
}

#: Slots that act on the computer: only tools/ may read them.
ACTING_SLOTS: frozenset[str] = frozenset({"shell", "desktop", "browser", "vault", "capture"})


class Backends:
    shell: ShellBackend
    desktop: DesktopBackend
    browser: BrowserBackend
    vault: VaultBackend
    secrets: SecretFilter
    memory: MemoryBackend
    recipes: RecipeStore
    capture: CaptureBackend
    schedule: ScheduleBackend
    brain: BrainBackend
    mcp: McpBackend
    stt: Transcriber

    def __init__(self) -> None:
        self._built: set[str] = set()
        for slot, (_proto, stub) in SLOTS.items():
            setattr(self, slot, stub())

    def register(self, slot: str, impl: Any) -> None:
        """Install a module's implementation. Checks it satisfies the slot's protocol."""
        if slot not in SLOTS:
            raise KeyError(f"unknown backend slot {slot!r}; known: {', '.join(SLOTS)}")
        proto, _stub = SLOTS[slot]
        if not isinstance(impl, proto):
            raise TypeError(f"{type(impl).__name__} does not implement {proto.__name__}")
        setattr(self, slot, impl)
        self._built.add(slot)

    def is_built(self, slot: str) -> bool:
        return slot in self._built
