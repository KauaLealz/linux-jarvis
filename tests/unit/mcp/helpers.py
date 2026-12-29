"""Shared test helpers for integrations/mcp: a fake keyring, a policy that asks, scripted answers."""

from __future__ import annotations

import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import keyring
import keyring.backend
import pytest

from linux_jarvis.policy.types import (
    Action,
    Answer,
    AskChannel,
    Category,
    Decision,
    Outcome,
    PolicyEngine,
    Question,
    RequestContext,
    Verdict,
)

FAKE_SERVER = Path(__file__).with_name("fake_plane_server.py")


def fake_entry(**extra: Any) -> dict[str, Any]:
    return {"command": sys.executable, "args": [str(FAKE_SERVER)], **extra}


class MemoryKeyring(keyring.backend.KeyringBackend):
    priority = 1  # type: ignore[assignment]

    def __init__(self) -> None:
        super().__init__()
        self.store: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, username: str) -> str | None:
        return self.store.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self.store[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        self.store.pop((service, username), None)


@pytest.fixture
def fake_keyring() -> Iterator[MemoryKeyring]:
    old = keyring.get_keyring()
    kr = MemoryKeyring()
    keyring.set_keyring(kr)
    try:
        yield kr
    finally:
        keyring.set_keyring(old)


class Scripted(AskChannel):
    """Answers questions in order; records them."""

    def __init__(self, *answers: str) -> None:
        self.answers = list(answers)
        self.questions: list[Question] = []

    async def ask(self, question: Question) -> Answer:
        self.questions.append(question)
        return Answer(self.answers.pop(0) if self.answers else "no")


class AskingPolicy(PolicyEngine):
    """Balanced-mode stand-in: read runs, everything else asks the user through ctx.ask."""

    def __init__(self) -> None:
        self.calls: list[Action] = []
        self.records: list[tuple[Action, Verdict, Outcome | None]] = []

    async def authorize(self, action: Action, ctx: RequestContext) -> Verdict:
        self.calls.append(action)
        if action.category == Category.READ:
            return Verdict(True, Decision.AUTO, "mode:balanced", category=action.category)
        answer = await ctx.ask.ask(Question(action.summary, dict(action.fields)))
        if answer.yes:
            return Verdict(True, Decision.ASKED, "user", category=action.category)
        return Verdict(False, Decision.REFUSED, "user", reason="the user said no", category=action.category)

    async def record(self, action: Action, verdict: Verdict, outcome: Outcome | None, ctx: RequestContext) -> None:
        self.records.append((action, verdict, outcome))
