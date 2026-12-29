"""Fake backends and a tool host for tests. Every call is recorded in ``calls``."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from linux_jarvis import paths
from linux_jarvis.audio.api import ListenState, TranscriptLine
from linux_jarvis.core.events import CancelToken, EventBus
from linux_jarvis.desktop.api import ActPlan, ActResult, OpenTarget, Snapshot, StepResult, WindowInfo
from linux_jarvis.integrations.vault.api import Credentials, LoginCandidate
from linux_jarvis.memory.api import MemoryItem, Recipe
from linux_jarvis.policy.types import Category, RequestContext, StubPolicy
from linux_jarvis.schedule.api import Reminder
from linux_jarvis.shell.api import CommandOutput, CommandPlan, TerminalState, TerminalView
from linux_jarvis.tools.backends import Backends

calls: list[tuple[str, Any]] = []


class FakeShell:
    def classify(self, command: str, *, changes: bool, cwd: str | None) -> CommandPlan:
        return CommandPlan(command, Category.EDIT if changes else Category.READ, sandboxed=not changes)

    async def run(self, plan: CommandPlan, *, cwd: str | None, timeout: float, cancel: CancelToken) -> CommandOutput:
        calls.append(("shell.run", plan.command))
        return CommandOutput(0, "x" * 5000 if "long" in plan.command else "hello")

    async def terminal(self, action: Any, *, id: Any, command: Any, cwd: Any, cancel: CancelToken) -> Any:
        calls.append(("shell.terminal", action))
        if action == "list":
            return [TerminalView("t1", TerminalState.IDLE, "")]
        return TerminalView(id or "t1", TerminalState.RUNNING, "$ ls")


WIN = WindowInfo("w1", "firefox", "Inbox - Gmail", pid=10, focused=True)


class FakeDesktop:
    async def window(self, ref: str | None) -> WindowInfo:
        if ref == "term":
            return WindowInfo("w2", "org.gnome.Ptyxis", "bash", terminal=True)
        return WIN

    async def resolve_open(self, target: str, app: str | None) -> OpenTarget:
        return OpenTarget("url", "firefox", site="mail.google.com", summary=target)

    async def open(self, target: OpenTarget, *, cancel: CancelToken) -> Snapshot:
        calls.append(("desktop.open", target.summary))
        return Snapshot(WIN, 'window: Firefox | Gmail\n[1] button "Compose"', 1)

    async def look(self, window: WindowInfo, *, find: str | None, image: bool, cancel: CancelToken) -> Snapshot:
        calls.append(("desktop.look", window.id))
        return Snapshot(window, '[129] checkbox "Aceito os termos" off', 1)

    async def plan_act(self, window: WindowInfo, steps: Sequence[Mapping[str, Any]]) -> ActPlan:
        return ActPlan(Category.EDIT, f"{len(steps)} steps in {window.app}", has_login=any("login" in s for s in steps))

    async def act(
        self,
        window: WindowInfo,
        steps: Sequence[Mapping[str, Any]],
        *,
        credentials: Credentials | None,
        cancel: CancelToken,
    ) -> ActResult:
        calls.append(("desktop.act", (len(steps), credentials is not None)))
        return ActResult(tuple(StepResult(i, True, "done") for i in range(len(steps))), changed="filled")


class FakeBrowser:
    async def current_url(self, window: WindowInfo) -> str | None:
        return "https://mail.google.com/mail/u/0/#inbox" if window.app == "firefox" else None


class FakeVault:
    async def find_login(self, url: str) -> LoginCandidate | None:
        return LoginCandidate("mail.google.com", "Gmail work", "id1") if "mail.google.com" in url else None

    async def credentials(self, candidate: LoginCandidate) -> Credentials:
        calls.append(("vault.credentials", candidate.item_id))
        return Credentials("ana", bytearray(b"secret"))


class FakeMemory:
    def __init__(self) -> None:
        self.items: dict[str, MemoryItem] = {"m1": MemoryItem("m1", "fact", "Ana is a designer", "Ana", 1.0, 1.0)}

    async def remember(self, text: str, *, kind: str, about: str | None, source: str) -> MemoryItem:
        calls.append(("memory.remember", kind))
        item = MemoryItem(f"m{len(self.items) + 1}", kind, text, about, 2.0, 2.0, source)
        self.items[item.id] = item
        return item

    async def recall(self, query: str, *, kind: str | None, limit: int) -> list[MemoryItem]:
        calls.append(("memory.recall", query))
        return [i for i in self.items.values() if query.lower() in i.body.lower()][:limit]

    async def get(self, id: str) -> MemoryItem | None:
        return self.items.get(id)

    async def forget(self, id: str) -> MemoryItem | None:
        calls.append(("memory.forget", id))
        return self.items.pop(id, None)

    async def context_block(self, request: str, *, app: str | None = None, names: Sequence[str] = ()) -> str:
        return ""


class FakeRecipes:
    def __init__(self) -> None:
        self.recipes: dict[str, Recipe] = {
            "hello": Recipe("hello", [{"run": {"command": "echo {who}"}}], params={"who": {"default": "Ana"}})
        }
        self.runs: list[bool] = []

    async def get(self, name: str) -> Recipe | None:
        return self.recipes.get(name)

    async def list(self) -> list[Recipe]:
        return list(self.recipes.values())

    async def save(self, recipe: Recipe) -> Recipe:
        calls.append(("recipes.save", recipe.name))
        self.recipes[recipe.name] = recipe
        return recipe

    async def delete(self, name: str) -> bool:
        return self.recipes.pop(name, None) is not None

    async def record_run(self, name: str, *, ok: bool, ms: int, trips: int) -> Recipe:
        self.runs.append(ok)
        return self.recipes[name]


class FakeCapture:
    async def resolve_app(self, app: str | None) -> str | None:
        return app or "firefox"

    async def start(self, app: str) -> ListenState:
        calls.append(("capture.start", app))
        return ListenState(True, app, 1)

    async def stop(self, app: str | None) -> ListenState:
        calls.append(("capture.stop", app))
        return ListenState(False, app)

    async def read(self, app: str | None, *, last: int = 20) -> ListenState:
        return ListenState(True, "firefox", 1, (TranscriptLine(1.0, "hello", None),))


class FakeSchedule:
    async def add(self, *, when: str, do: str, repeat: str | None, external_text: bool = False) -> Reminder:
        calls.append(("schedule.add", do))
        return Reminder("r1", do, when, repeat)

    async def list(self) -> list[Reminder]:
        return [Reminder("r1", "call Ana", "2026-12-28T15:00")]

    async def cancel(self, id: str) -> Reminder | None:
        return Reminder(id, "call Ana", "2026-12-28T15:00") if id == "r1" else None


def fake_backends() -> Backends:
    b = Backends()
    for slot, impl in {
        "shell": FakeShell(),
        "desktop": FakeDesktop(),
        "browser": FakeBrowser(),
        "vault": FakeVault(),
        "memory": FakeMemory(),
        "recipes": FakeRecipes(),
        "capture": FakeCapture(),
        "schedule": FakeSchedule(),
    }.items():
        b.register(slot, impl)
    return b


@dataclass
class Host:
    """Minimal ToolHost."""

    paths: paths.Paths
    backends: Backends
    bus: EventBus
    policy: StubPolicy = field(default_factory=StubPolicy)
    request: RequestContext | None = None

    def current_request(self) -> RequestContext | None:
        return self.request
