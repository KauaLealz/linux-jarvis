"""Fakes for the schedule tests: a notifier and a brain that record what they got."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest

from linux_jarvis.core.api import Quota, TurnResult
from linux_jarvis.core.events import Event, EventBus
from linux_jarvis.paths import Paths
from linux_jarvis.schedule.store import Schedule
from linux_jarvis.tools.backends import Backends


class FakeNotifier:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []

    async def notify(self, title: str, body: str) -> None:
        self.sent.append((title, body))


class FakeBrain:
    def __init__(self, answer: str = "Sent the report to Ana.") -> None:
        self.answer = answer
        self.submits: list[dict[str, Any]] = []

    async def oneshot(self, *, kind: Any, system: str, text: str, model: Any = "quick", tools: Any = "none") -> str:
        raise AssertionError("schedule never uses oneshot")

    async def submit(
        self,
        text: str,
        *,
        origin: Any,
        accepted_offer: str | None = None,
        extra_context: str = "",
        external_text: bool = False,
    ) -> TurnResult:
        self.submits.append({"text": text, "origin": origin, "extra": extra_context, "external_text": external_text})
        return TurnResult(1, "done", self.answer, ["- item"])

    def quota(self) -> Quota:
        return Quota(None, None)


class Recorder:
    def __init__(self, bus: EventBus) -> None:
        self.events: list[Event] = []
        bus.subscribe(None, self.events.append)

    def of(self, kind: type) -> list[Any]:
        return [e for e in self.events if isinstance(e, kind)]


@pytest.fixture
def notifier() -> FakeNotifier:
    return FakeNotifier()


@pytest.fixture
async def bus() -> EventBus:
    import asyncio

    b = EventBus()
    b.bind(asyncio.get_running_loop())
    return b


@pytest.fixture
def recorder(bus: EventBus) -> Recorder:
    return Recorder(bus)


@pytest.fixture
async def sched(jpaths: Paths, bus: EventBus, notifier: FakeNotifier) -> AsyncIterator[Schedule]:
    s = Schedule(db=jpaths.schedule_db, bus=bus, backends=Backends(), notifier=notifier)
    s.start()
    yield s
    await s.stop()
