"""Fakes for the watch tests and the proof daemon: a scripted desktop, a policy that
lets the proactive look read allowed apps, a brain and a notifier that record calls."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any, Literal

import tomlkit

from linux_jarvis.config import Config
from linux_jarvis.core.api import ModelTier, OneshotKind, Quota, TurnResult
from linux_jarvis.core.events import CancelToken, EventBus, GLibLoop, ThreadLoop
from linux_jarvis.desktop.api import Snapshot, WindowInfo
from linux_jarvis.paths import Paths
from linux_jarvis.policy.types import (
    Action,
    AppPermission,
    Category,
    Decision,
    Mode,
    Origin,
    Outcome,
    PolicyEngine,
    RequestContext,
    Verdict,
)
from linux_jarvis.server import CommandRegistry
from linux_jarvis.subsystem import DaemonContext
from linux_jarvis.watch.events import trigger_line
from linux_jarvis.watch.offers import Offer, OnReply
from tests import fakes

BORING = "\n".join(f'[{i}] text "line {i} of a quiet document about gardening"' for i in range(1, 8))


class ScriptedDesktop(fakes.FakeDesktop):
    """The active window and its text are plain attributes the test changes."""

    def __init__(self) -> None:
        self.win = WindowInfo("w1", "org.gnome.TextEditor", "notes.txt", pid=10, focused=True)
        self.text = BORING
        self.reads: list[str] = []
        self.refs: list[str | None] = []  # what look(window=...) asked for

    async def window(self, ref: str | None) -> WindowInfo:
        self.refs.append(ref)
        return self.win

    async def look(self, window: WindowInfo, *, find: str | None, image: bool, cancel: CancelToken) -> Snapshot:
        assert not image, "the watcher never reads images"
        self.reads.append(window.id)
        return Snapshot(window, f"window: {window.app} | {window.title}\n{self.text}", 1)


class WatchPolicy(PolicyEngine):
    """Proactive reads of allowed apps pass; everything else is refused. Also a
    ``PolicyQueries`` (mode and ``app_permission``), like the real engine."""

    def __init__(
        self,
        allowed: Iterable[str] = ("org.gnome.TextEditor", "firefox", "zoom"),
        sites: dict[str, AppPermission] | None = None,
    ) -> None:
        self.allowed = set(allowed)
        self.sites = sites or {"mail.google.com": AppPermission.ON_REQUEST, "meubanco.com.br": AppPermission.BLOCKED}
        self.calls: list[Action] = []

    @property
    def mode(self) -> Mode:
        return Mode.BALANCED

    @property
    def mode_until(self) -> float | None:
        return None

    def app_permission(self, app: str | None, site: str | None = None) -> AppPermission | None:
        """The side-effect-free lookup the watcher's AppGate uses for metadata: the
        stricter of the app and the site (a site with no entry follows the app)."""
        if app not in self.allowed:
            return AppPermission.BLOCKED
        return self.sites.get(site or "", AppPermission.ALLOWED)

    async def authorize(self, action: Action, ctx: RequestContext) -> Verdict:
        self.calls.append(action)
        if action.category == Category.READ and action.app in self.allowed:
            return Verdict(True, Decision.AUTO, "test:allowed", category=action.category)
        return Verdict(False, Decision.REFUSED, "test:blocked", reason=f"{action.app} is blocked")

    async def record(self, action: Action, verdict: Verdict, outcome: Outcome | None, ctx: RequestContext) -> None:
        return None


@dataclass
class FakeBrain:
    """Answers one sentence when the summary holds a trigger word, else <quiet/>."""

    looks: list[str] = field(default_factory=list)
    submits: list[dict[str, Any]] = field(default_factory=list)
    used_percent: float | None = None
    reply: str | None = None  # fixed reply, when set

    async def oneshot(
        self,
        *,
        kind: OneshotKind,
        system: str,
        text: str,
        model: ModelTier = "quick",
        tools: Literal["none", "memory"] = "none",
    ) -> str:
        assert kind == "look" and model == "quick" and tools == "none"
        self.looks.append(text)
        if self.reply is not None:
            return self.reply
        return "The build failed because a module is missing; want me to look?" if trigger_line(text) else "<quiet/>"

    async def submit(
        self, text: str, *, origin: Origin, accepted_offer: str | None = None, extra_context: str = ""
    ) -> TurnResult:
        self.submits.append({"text": text, "origin": origin, "accepted_offer": accepted_offer, "extra": extra_context})
        return TurnResult(1, "done", "ok")

    def quota(self) -> Quota:
        return Quota(self.used_percent, None)


@dataclass
class FakeNotifier:
    offers: list[Offer] = field(default_factory=list)
    infos: list[tuple[str, str]] = field(default_factory=list)
    callbacks: dict[int, OnReply] = field(default_factory=dict)

    async def offer(self, offer: Offer, on_reply: OnReply) -> None:
        self.offers.append(offer)
        self.callbacks[offer.id] = on_reply

    async def info(self, title: str, message: str) -> None:
        self.infos.append((title, message))


def make_ctx(p: Paths, *, policy: PolicyEngine | None = None, brain: FakeBrain | None = None) -> DaemonContext:
    backends = fakes.fake_backends()
    desktop = ScriptedDesktop()
    backends.register("desktop", desktop)
    backends.register("brain", brain or FakeBrain())
    ctx = DaemonContext(
        paths=p,
        # Quiet hours off: the default 22:00-07:30 would skip every look when the suite runs at night.
        config=Config(p.config_file, tomlkit.parse('[voice]\nquiet_hours = ""\n')),
        bus=EventBus(),
        commands=CommandRegistry(),
        glib=GLibLoop(),
        audio_loop=ThreadLoop("audio"),
        backends=backends,
    )
    ctx.set_policy(policy or WatchPolicy())
    return ctx
