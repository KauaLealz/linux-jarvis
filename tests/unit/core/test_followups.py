"""Wave 3 follow-ups of core: submit(language, approved), tool outcomes, ask channels, trips,
stored timings, site, voice pause, locked screen, reminders, offers and the listening line."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from typing import Any

from linux_jarvis.core.api import ToolOutcome, TurnResult
from linux_jarvis.core.events import (
    ActiveWindowChanged,
    CallStarted,
    Event,
    ReminderDue,
    RequestDone,
    RequestStarted,
    RequestStep,
    ScreenLocked,
    StopRequested,
)
from linux_jarvis.policy.types import (
    Action,
    Answer,
    AskChannel,
    Category,
    NoAskChannel,
    Origin,
    Question,
    RequestContext,
    Verdict,
)
from linux_jarvis.protocol import PeerInfo

from .conftest import Harness

RECALL = 'TOOL recall {"query": "designer"}'


class SeeingPolicy:
    """Wraps the harness policy to keep what each authorized action carried."""

    def __init__(self, core: Harness) -> None:
        self.inner = core.ctx.policy
        self.seen: list[tuple[Action, RequestContext]] = []
        real = self.inner.authorize

        async def authorize(action: Action, ctx: RequestContext) -> Verdict:
            self.seen.append((action, ctx))
            return await real(action, ctx)

        self.inner.authorize = authorize  # type: ignore[method-assign]


async def test_submit_carries_language_and_the_list_token_out_of_band(core: Harness) -> None:
    seeing = SeeingPolicy(core)
    result = await core.ctx.backends.brain.submit(RECALL, origin=Origin.OFFER, language="pt", approved="tok-123")
    assert result.state == "done"
    action, ctx = seeing.seen[-1]
    assert action.details.get("approved") == "tok-123" and ctx.language == "pt"
    prompt = core.received("prompt")[-1]["prompt"]
    assert "tok-123" not in prompt and "| language: pt" in prompt
    # The next turn, without a token, carries none.
    await core.ctx.backends.brain.submit(RECALL, origin=Origin.OFFER)
    assert "approved" not in seeing.seen[-1][0].details


async def test_outcomes_come_from_the_policy_log(core: Harness) -> None:
    from linux_jarvis.policy.apps import PolicyState
    from linux_jarvis.policy.engine import Engine

    engine = Engine(core.ctx.paths, bus=core.ctx.bus)
    engine.load()
    engine.state = PolicyState()
    engine.refresh = lambda: None  # type: ignore[method-assign]
    core.ctx.set_policy(engine)
    result = await core.ctx.backends.brain.submit(RECALL, origin=Origin.CLI)
    assert result.outcomes == [ToolOutcome("recall", None, Category.READ, True)]


async def test_mcp_outcome_names_the_server(core: Harness) -> None:
    store = core.runner.store
    turn = store.start("offer", "save the minutes")
    db = store._db()
    for tool, app, cat, ok, summary in (
        ("mcp", None, "send_change", 1, "outline: create_document (title=Minutes)"),
        ("mcp", "plane", "send_change", None, "plane: create_issue"),
        ("run", None, "read", 1, "ls ~/Downloads"),
    ):
        db.execute(
            "INSERT INTO actions (turn_id, at, tool, app, category, decision, decided_by, summary, ok) "
            "VALUES (?, 0, ?, ?, ?, 'auto', 'mode', ?, ?)",
            (turn, tool, app, cat, summary, ok),
        )
    assert store.outcomes(turn) == [
        ToolOutcome("mcp", "outline", Category.SEND_CHANGE, True),
        ToolOutcome("mcp", "plane", Category.SEND_CHANGE, False),  # refused: no outcome logged
        ToolOutcome("run", None, Category.READ, True),
    ]


@dataclass
class Channel(AskChannel):
    made_for: list[RequestContext] = field(default_factory=list)

    async def ask(self, question: Question) -> Answer:
        return Answer("yes")


async def test_submit_asks_through_the_channel_registered_for_its_origin(core: Harness) -> None:
    channel = Channel()

    def factory(req: RequestContext) -> AskChannel:
        channel.made_for.append(req)
        return channel

    core.ctx.set_ask_channel(Origin.SCHEDULE, factory)
    seeing = SeeingPolicy(core)
    await core.ctx.backends.brain.submit(RECALL, origin=Origin.SCHEDULE)
    req = seeing.seen[-1][1]
    assert channel.made_for == [req] and req.ask.inner is channel  # type: ignore[attr-defined]
    await core.ctx.backends.brain.submit(RECALL, origin=Origin.VOICE)  # nothing registered
    assert isinstance(seeing.seen[-1][1].ask.inner, NoAskChannel)  # type: ignore[attr-defined]


async def test_request_done_carries_trips_and_the_turn_keeps_its_timings(core: Harness) -> None:
    result = await core.runner.run(RECALL, RequestContext(origin=Origin.CLI, language="en"))
    await core.ctx.bus.drain()
    done = [e for e in core.of(RequestDone) if e.turn_id == result.turn_id]
    assert [d.trips for d in done] == [2]
    stored = json.loads(core.runner.store.get(result.turn_id)["timings"])
    assert stored["trips"] == 2 and stored["total"] >= stored["first_say"] > 0
    assert set(stored) >= {"wait", "context", "sources", "first_text", "first_say", "total"}


async def test_site_reaches_policy_rules_and_memory(core: Harness) -> None:
    from linux_jarvis.integrations.mcp.api import NotBuiltMcp
    from linux_jarvis.policy.types import AppPermission

    from .test_turn_fake_acp import BlockMemory

    asked: list[tuple[str | None, str | None]] = []

    class Rules(NotBuiltMcp):
        def servers(self) -> list[Any]:
            return []

        def rules_for(self, *, app: str | None, site: str | None, servers: list[str]) -> str:
            asked.append((app, site))
            return "confirm the recipient" if site == "mail.google.com" else ""

    core.ctx.backends.register("mcp", Rules())
    mem = BlockMemory("memories: Ana is a designer")
    core.ctx.backends.register("memory", mem)
    core.ctx.policy.apps["mail.google.com"] = AppPermission.ON_REQUEST  # type: ignore[attr-defined]
    core.ctx.bus.post(ActiveWindowChanged(app="firefox", title="Inbox", window_id="w1", site="mail.google.com"))
    await core.ctx.bus.drain()
    shown = (await core.runner.run("CONTEXT hi", RequestContext(origin=Origin.CLI))).shown[0]
    assert ("firefox", "mail.google.com") in core.ctx.policy.asked_for  # type: ignore[attr-defined]
    assert ("firefox", "mail.google.com") in asked and mem.asked[-1][1] == "mail.google.com"
    assert "memories: Ana is a designer\nrules: confirm the recipient" in shown


async def _turn_id(core: Harness) -> int:
    for _ in range(200):
        started = core.of(RequestStarted)
        if started:
            return started[-1].turn_id
        await asyncio.sleep(0.01)
    raise AssertionError("the turn did not start")


async def test_voice_pause_holds_the_next_tool_step_until_resumed(core: Harness) -> None:
    from linux_jarvis.audio.events import VoicePaused, VoiceResumed

    core.configure(delay=0.4)  # the adapter waits before calling the tool
    task = asyncio.ensure_future(core.runner.run(RECALL, RequestContext(origin=Origin.CLI)))
    turn = await _turn_id(core)
    core.ctx.bus.post(VoicePaused(turn_id=turn))
    await core.ctx.bus.drain()
    await asyncio.sleep(1.0)
    assert not [e for e in core.of(RequestStep) if e.turn_id == turn] and not task.done()
    core.ctx.bus.post(VoiceResumed(turn_id=turn))
    result = await asyncio.wait_for(task, 5)
    await core.ctx.bus.drain()
    assert result.state == "done" and [e.tool for e in core.of(RequestStep) if e.turn_id == turn] == ["recall"]


async def test_stop_during_a_voice_pause_cancels_without_running_the_step(core: Harness) -> None:
    from linux_jarvis.audio.events import VoicePaused

    core.configure(delay=0.4)
    task = asyncio.ensure_future(core.runner.run(RECALL, RequestContext(origin=Origin.CLI)))
    turn = await _turn_id(core)
    core.ctx.bus.post(VoicePaused(turn_id=turn))
    await asyncio.sleep(0.8)
    core.ctx.bus.post(StopRequested(source="voice"))
    result = await asyncio.wait_for(task, 5)
    await core.ctx.bus.drain()
    assert result.state == "cancelled"
    assert not [e for e in core.of(RequestStep) if e.turn_id == turn]  # recall never ran


class FakeRequest:
    def __init__(self, text: str, *, from_jarvis: bool = False) -> None:
        self.args = {"text": text}
        self.peer = PeerInfo(1, 1000, 1000, "", from_jarvis)
        self.tty = False

    def arg(self, name: str, default: Any = None) -> Any:
        return self.args.get(name, default)


class FakeReply:
    def __init__(self) -> None:
        self.cancelled = asyncio.Event()
        self.said: list[str] = []

    async def say(self, text: str, show: str = "") -> None:
        self.said.append(text)

    async def step(self, ok: bool, text: str) -> None:
        pass


async def test_cli_request_from_a_jarvis_terminal_gets_no_questions(core: Harness) -> None:
    seen: list[RequestContext] = []

    async def run(text: str, req: RequestContext, **kw: Any) -> TurnResult:
        seen.append(req)
        return TurnResult(1, "done")

    core.runner.run = run
    await core.core.on_ask(FakeRequest("hi", from_jarvis=True), FakeReply())  # type: ignore[arg-type]
    await core.core.on_ask(FakeRequest("hi"), FakeReply())  # type: ignore[arg-type]
    assert isinstance(seen[0].ask.inner, NoAskChannel)  # type: ignore[attr-defined]
    assert type(seen[1].ask.inner).__name__ == "ReplyAskChannel"  # type: ignore[attr-defined]


async def test_cli_request_waits_for_the_unlock(core: Harness) -> None:
    core.ctx.bus.post(ScreenLocked(locked=True))
    await core.ctx.bus.drain()
    reply = FakeReply()
    task = asyncio.ensure_future(core.core.on_ask(FakeRequest("hello"), reply))  # type: ignore[arg-type]
    await asyncio.sleep(0.5)
    assert not task.done() and core.runner.store.count_since(0) == 0
    assert reply.said == ["The screen is locked; your request runs when you unlock it."]
    core.ctx.bus.post(ScreenLocked(locked=False))
    data = await asyncio.wait_for(task, 5)
    assert data is not None and data["state"] == "done"


async def test_stop_drops_a_request_waiting_for_the_unlock(core: Harness) -> None:
    core.ctx.bus.post(ScreenLocked(locked=True))
    await core.ctx.bus.drain()
    reply = FakeReply()
    task = asyncio.ensure_future(core.core.on_ask(FakeRequest("hello"), reply))  # type: ignore[arg-type]
    await asyncio.sleep(0.2)
    core.ctx.bus.post(StopRequested(source="cli"))
    assert await asyncio.wait_for(task, 3) is None
    assert reply.cancelled.is_set() and core.runner.store.count_since(0) == 0


async def test_core_never_runs_a_reminder(core: Harness) -> None:
    core.ctx.bus.post(ReminderDue(reminder_id="r1", text="call Ana", do="Remind the user to call Ana"))
    await core.ctx.bus.drain()
    await asyncio.sleep(0.3)
    assert not core.of(RequestStarted) and not core.received("prompt")


async def test_accepted_offer_turn_has_the_external_text_mark(core: Harness) -> None:
    seeing = SeeingPolicy(core)
    await core.ctx.backends.brain.submit(
        RECALL, origin=Origin.OFFER, accepted_offer="explain the error", extra_context="Traceback ..."
    )
    action, ctx = seeing.seen[-1]
    assert ctx.external_text and action.external_text
    assert core.runner.conversation.external_text  # stays for the conversation


async def test_marked_reminder_turn_has_the_external_text_mark(core: Harness) -> None:
    """A reminder added while the mark was on runs with it (plan 1105-1109)."""
    seeing = SeeingPolicy(core)
    await core.ctx.backends.brain.submit(RECALL, origin=Origin.SCHEDULE, external_text=True)
    action, ctx = seeing.seen[-1]
    assert ctx.external_text and action.external_text


@dataclass(frozen=True, kw_only=True)
class CaptureLineAdded(Event):  # same name and field as capture's own event
    capture_id: int
    app: str


@dataclass(frozen=True, kw_only=True)
class CaptureEnded(Event):
    capture_id: int
    app: str


async def test_listening_line_while_a_capture_runs(core: Harness) -> None:
    core.ctx.bus.post(CallStarted(app="firefox"))
    core.ctx.bus.post(CaptureLineAdded(capture_id=1, app="firefox"))
    await core.ctx.bus.drain()
    shown = (await core.runner.run("CONTEXT what did they decide?", RequestContext(origin=Origin.CLI))).shown[0]
    assert "listening to Firefox (a meeting): answer in writing inside <show>" in shown.splitlines()
    core.ctx.bus.post(CaptureEnded(capture_id=1, app="firefox"))
    await core.ctx.bus.drain()
    shown = (await core.runner.run("CONTEXT and now?", RequestContext(origin=Origin.CLI))).shown[0]
    assert "listening to" not in shown
