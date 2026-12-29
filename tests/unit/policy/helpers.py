"""Shared fakes for the policy tests: an answering channel and a clickable confirmer."""

from __future__ import annotations

import asyncio
from pathlib import Path

from linux_jarvis.core.events import EventBus
from linux_jarvis.paths import Paths
from linux_jarvis.policy.ask import Confirmer
from linux_jarvis.policy.engine import Engine
from linux_jarvis.policy.types import NO_ANSWER, Answer, AskChannel, Question


class Channel(AskChannel):
    """Answers every question with ``value`` (None: waits for the timeout, then no answer)."""

    def __init__(self, value: str | None = "yes", countdown: str | None = "go") -> None:
        self.value = value
        self.countdown = countdown
        self.questions: list[Question] = []

    async def ask(self, question: Question) -> Answer:
        self.questions.append(question)
        value = self.countdown if "cancel" in question.options else self.value
        if value is None:
            await asyncio.sleep(question.timeout)
            return NO_ANSWER
        return Answer(value)


class FakeConfirmer(Confirmer):
    """The notification: ``click(True)`` simulates pressing Allow, ``click(False)`` Cancel."""

    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.shown: list[tuple[str, str, asyncio.Future[bool]]] = []

    async def show(self, title: str, body: str, *, allow: str, deny: str, timeout: float) -> asyncio.Future[bool]:
        if self.fail:
            from linux_jarvis import errors

            raise errors.JarvisError("no notifications", "fix them", code="no_notification")
        fut: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
        self.shown.append((title, body, fut))
        return fut

    async def click(self, allow: bool = True) -> None:
        fut = self.shown[-1][2]
        fut.set_result(allow)
        for _ in range(5):
            await asyncio.sleep(0)


class Clock:
    def __init__(self, now: float = 1_767_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def make_engine(p: Paths, **kw: object) -> Engine:
    bus = EventBus(asyncio.get_running_loop())
    engine = Engine(p, bus=bus, confirmer=kw.pop("confirmer", FakeConfirmer()), **kw)  # type: ignore[arg-type]
    engine.load()
    return engine


def write_apps(p: Paths, text: str) -> Path:
    p.apps_file.parent.mkdir(parents=True, exist_ok=True)
    p.apps_file.write_text(text)
    return p.apps_file
