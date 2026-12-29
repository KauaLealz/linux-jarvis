"""A core subsystem wired to the fake ACP adapter (tests/unit/core/fake_adapter.py)."""

from __future__ import annotations

import json
import shlex
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from linux_jarvis.config import Config
from linux_jarvis.core.events import Event, EventBus, GLibLoop, ThreadLoop
from linux_jarvis.core.service import CoreService
from linux_jarvis.paths import Paths
from linux_jarvis.policy.types import AppPermission, Category, Mode, StubPolicy
from linux_jarvis.server import CommandRegistry
from linux_jarvis.subsystem import DaemonContext
from linux_jarvis.tools import runtime
from tests import fakes

FAKE = Path(__file__).with_name("fake_adapter.py")


class Policy(StubPolicy):
    """Stub policy that also answers the ``PolicyQueries`` core uses for the context."""

    def __init__(self) -> None:
        super().__init__(allow={Category.READ})
        self.apps: dict[str, AppPermission] = {}
        self.mode = Mode.BALANCED
        self.mode_until: float | None = None
        self.asked_for: list[tuple[str | None, str | None]] = []

    def app_permission(self, app: str | None, site: str | None = None) -> AppPermission | None:
        self.asked_for.append((app, site))
        return self.apps.get(site or "") or self.apps.get(app or "")


class Harness:
    def __init__(self, ctx: DaemonContext, core: CoreService, log: Path) -> None:
        self.ctx = ctx
        self.core = core
        self.log = log
        self.events: list[Event] = []
        ctx.bus.subscribe(None, self.events.append)

    @property
    def runner(self) -> Any:
        assert self.core.runner is not None
        return self.core.runner

    @property
    def brain(self) -> Any:
        assert self.core.brain is not None
        return self.core.brain

    def received(self, kind: str | None = None) -> list[dict[str, Any]]:
        if not self.log.exists():
            return []
        rows = [json.loads(line) for line in self.log.read_text().splitlines() if line.strip()]
        return [r for r in rows if kind is None or r["kind"] == kind]

    def configure(self, **settings: Any) -> None:
        Path(f"{self.log}.cfg.json").write_text(json.dumps(settings))

    def of(self, cls: type[Event]) -> list[Any]:
        return [e for e in self.events if isinstance(e, cls)]


@pytest.fixture
async def core(jpaths: Paths, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AsyncIterator[Harness]:
    import asyncio

    log = tmp_path / "fake.jsonl"
    monkeypatch.setenv("JARVIS_ACP_ADAPTER", " ".join(shlex.quote(str(x)) for x in (sys.executable, FAKE, log)))
    bus = EventBus(asyncio.get_running_loop())
    ctx = DaemonContext(
        paths=jpaths,
        config=Config(jpaths.config_file, None),
        bus=bus,
        commands=CommandRegistry(),
        glib=GLibLoop(),
        audio_loop=ThreadLoop("audio"),
        backends=fakes.fake_backends(),
        policy=Policy(),
    )
    runtime.install(ctx)
    svc = CoreService()
    await svc.start(ctx)
    h = Harness(ctx, svc, log)
    try:
        yield h
    finally:
        await svc.stop()
        runtime.install(None)
