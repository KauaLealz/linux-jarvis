"""The capture subsystem end to end inside one process: offer, policy, recording on the
audio thread, the listen command, the end of a meeting. Fakes only: no device, no Claude."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from typing import Any

import pytest

from linux_jarvis import tools
from linux_jarvis.audio.capture.engine import CaptureEnded, CaptureLineAdded, Engine
from linux_jarvis.audio.capture.pulse import Stream
from linux_jarvis.audio.capture.service import CaptureService
from linux_jarvis.audio.capture.store import CaptureStore
from linux_jarvis.audio.capture.summary import ACCEPTED
from linux_jarvis.config import Config
from linux_jarvis.core.api import ToolOutcome, TurnResult
from linux_jarvis.core.events import EventBus, GLibLoop, Say, ThreadLoop
from linux_jarvis.desktop.api import WindowInfo
from linux_jarvis.paths import Paths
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
from linux_jarvis.server import CommandRegistry, Request
from linux_jarvis.subsystem import DaemonContext
from linux_jarvis.tools import runtime
from tests import fakes
from tests.unit.capture.test_engine import APP_PCM, MIC_PCM, Clock, FakeParec, FakeSTT


class ScriptedAsk(AskChannel):
    def __init__(self, *answers: str) -> None:
        self.answers = list(answers)
        self.questions: list[Question] = []

    async def ask(self, question: Question) -> Answer:
        self.questions.append(question)
        return Answer(self.answers.pop(0) if self.answers else "no")


class AskingPolicy(PolicyEngine):
    """Sensitive asks through the request's channel; blocked apps are refused silently."""

    def __init__(self, blocked: set[str] | None = None) -> None:
        self.blocked = blocked or set()
        self.records: list[tuple[Action, Verdict]] = []

    async def authorize(self, action: Action, ctx: RequestContext) -> Verdict:
        if action.app in self.blocked:
            return Verdict(False, Decision.REFUSED, "app:blocked", reason=f"{action.app} is blocked")
        if action.category in (Category.SENSITIVE, Category.EDIT):
            yes = (await ctx.ask.ask(Question(action.summary, action.fields))).yes
            return Verdict(yes, Decision.ASKED if yes else Decision.REFUSED, "user")
        return Verdict(True, Decision.AUTO, "mode")

    async def record(self, action: Action, verdict: Verdict, outcome: Outcome | None, ctx: RequestContext) -> None:
        self.records.append((action, verdict))


class FakeBrain:
    """``outcomes``: the MCP steps the save turn reports (core's ``TurnResult.outcomes``)."""

    def __init__(self) -> None:
        self.oneshots: list[dict[str, Any]] = []
        self.submits: list[tuple[str, dict[str, Any]]] = []
        self.outcomes = [
            ToolOutcome("mcp", "outline", Category.SEND_CHANGE, True),
            ToolOutcome("mcp", "plane", Category.SEND_CHANGE, True),
        ]

    async def oneshot(self, **kwargs: Any) -> str:
        self.oneshots.append(kwargs)
        return json.dumps(
            {
                "title": "Sprint",
                "summary": "Deadline set for Friday.",
                "decisions": ["Ship on Friday"],
                "tasks": [{"task": "Write the report", "owner": "Bruno", "due": "2027-01-08"}],
            }
        )

    async def submit(self, text: str, **kwargs: Any) -> TurnResult:
        self.submits.append((text, kwargs))
        return TurnResult(7, "done", "Saved.", outcomes=list(self.outcomes))

    def quota(self) -> Any:
        return None


class PassFilter:
    def redact(self, text: str) -> str:
        return text


class Harness:
    def __init__(self, ctx: DaemonContext, svc: CaptureService, clock: Clock, brain: FakeBrain) -> None:
        self.ctx, self.svc, self.clock, self.brain = ctx, svc, clock, brain
        self.events: list[Any] = []
        self.procs: list[FakeParec] = []
        ctx.bus.subscribe(None, self.events.append)

    async def feed(self, fn: Callable[..., Any], *args: Any) -> None:
        await self.svc.audio_fn(fn, *args)

    async def tick(self, advance: float = 0.0) -> None:
        self.clock.now += advance
        await self.svc.on_audio(self.svc.engine.tick())

    async def until(self, cond: Callable[[], bool], timeout: float = 5.0) -> None:
        for _ in range(int(timeout / 0.02)):
            if cond():
                return
            await asyncio.sleep(0.02)
        raise AssertionError("condition not reached")

    def of(self, kind: type) -> list[Any]:
        return [e for e in self.events if isinstance(e, kind)]

    async def call(self, pid: int = 10, app: str = "firefox") -> None:
        await self.feed(self.svc.engine.stream_added, Stream(1, "play", app, pid, "Firefox"))
        await self.feed(self.svc.engine.stream_added, Stream(2, "rec", app, pid, "Firefox", source="alsa_input.mic"))
        await self.tick(1.3)


@pytest.fixture
async def make(jpaths: Paths) -> AsyncIterator[Callable[..., Any]]:
    made: list[tuple[CaptureService, ThreadLoop]] = []

    async def build(asker: AskChannel, policy: PolicyEngine) -> Harness:
        bus = EventBus()
        bus.bind(asyncio.get_running_loop())
        audio = ThreadLoop("audio").start()
        backends = fakes.fake_backends()
        brain = FakeBrain()
        backends.register("brain", brain)
        backends.register("secrets", PassFilter())
        ctx = DaemonContext(
            paths=jpaths,
            config=Config(jpaths.config_file, None),
            bus=bus,
            commands=CommandRegistry(),
            glib=GLibLoop(),
            audio_loop=audio,
            backends=backends,
            policy=policy,
        )
        clock = Clock()
        stt = FakeSTT(["vamos fechar o prazo na sexta", "eu fico com o relatório"], ["combinado"])
        h_procs: list[FakeParec] = []

        async def spawn(argv: list[str]) -> FakeParec:
            proc = FakeParec(MIC_PCM if argv[1].startswith("--device=") else APP_PCM)
            h_procs.append(proc)
            return proc

        engine = Engine(
            CaptureStore(jpaths.db_file),
            transcriber=lambda: stt,
            post=bus.post,
            redact=lambda s: backends.secrets.redact(s),
            spawner=spawn,
            clock=clock,
        )
        svc = CaptureService(engine=engine, asker=asker, watch_pulse=False)
        runtime.install(ctx)
        await svc.start(ctx)
        made.append((svc, audio))
        h = Harness(ctx, svc, clock, brain)
        h.procs = h_procs
        return h

    yield build
    for svc, audio in made:
        await svc.stop()
        audio.stop()
    runtime.install(None)


async def test_call_offer_yes_records_then_summary_and_one_yes_saves_everything(make: Any) -> None:
    fakes.calls.clear()
    # offer, your voice, save the list, reminders, and policy's own question for the edit
    ask = ScriptedAsk("yes", "yes", "yes", "yes", "yes")
    h: Harness = await make(ask, AskingPolicy())
    await h.call()
    await h.until(lambda: len(h.of(CaptureLineAdded)) == 3)
    offer, voice = ask.questions[:2]
    assert offer.title == "listen to firefox" and offer.fields == {"App": "firefox"}
    assert voice.title == "Record your voice too?"  # the mute button is not readable here
    assert h.svc.status().rows["listening"].text.startswith("call in firefox")

    await h.feed(h.svc.engine.stream_removed, "rec", 2)
    await h.tick()
    await h.tick(3.1)
    await h.until(lambda: len(ask.questions) >= 4)
    assert h.brain.oneshots[0]["kind"] == "summary" and "(no name)" not in h.brain.oneshots[0]["text"]
    shown = [e for e in h.of(Say) if e.show]
    assert shown and "Write the report — Bruno (2027-01-08)" in shown[0].show
    save = ask.questions[2]
    assert save.title == "Save the minutes to Outline and the tasks to Plane?"
    assert "Write the report — Bruno (2027-01-08)" in save.fields["Tasks"]
    text, kwargs = h.brain.submits[0]
    assert kwargs["accepted_offer"] == ACCEPTED and "Outline" in text and "Plane" in text
    assert kwargs["approved"] is None  # no list grant while policy has no list approval
    await h.until(lambda: ("schedule.add", "Task from the meeting: Write the report") in fakes.calls)
    capture_id = h.of(CaptureEnded)[0].capture_id
    saved = await h.svc.audio_fn(
        lambda: h.svc.engine.store.conn.execute("SELECT saved_to FROM captures WHERE id=?", (capture_id,)).fetchone()[0]
    )
    assert saved == "outline+plane"
    assert h.svc.status().rows["listening"].text == "off"


async def test_declined_offer_records_nothing(make: Any) -> None:
    ask = ScriptedAsk("no")
    h: Harness = await make(ask, AskingPolicy())
    await h.call()
    await h.until(lambda: len(ask.questions) == 1)
    await asyncio.sleep(0.1)
    assert h.procs == [] and not h.svc.engine.sessions


async def test_blocked_app_gets_no_offer(make: Any) -> None:
    ask = ScriptedAsk("yes")
    policy = AskingPolicy(blocked={"firefox"})
    h: Harness = await make(ask, policy)
    await h.call()
    await h.until(lambda: bool(policy.records))
    assert ask.questions == [] and h.procs == []


async def test_chrome_is_warned_before_starting(make: Any) -> None:
    ask = ScriptedAsk("no")
    h: Harness = await make(ask, AskingPolicy())
    await h.call(pid=30, app="google-chrome")
    await h.until(lambda: len(ask.questions) == 1)
    assert "Firefox is better for meetings" in ask.questions[0].fields["Note"]


class FakeReply:
    def __init__(self) -> None:
        self.cancelled = asyncio.Event()
        self.sent: list[tuple[str, dict[str, Any]]] = []
        self.asked: list[str] = []

    async def ask(self, title: str, fields: Any = None, **_kw: Any) -> Answer:
        self.asked.append(title)  # the question shows in the terminal that ran jarvis listen
        return Answer("yes")

    async def say(self, text: str, show: str = "") -> None:
        self.sent.append(("say", {"text": text}))

    async def event(self, ev: str, **fields: Any) -> None:
        self.sent.append((ev, fields))


async def test_listen_command_starts_streams_lines_and_listen_off_stops(make: Any) -> None:
    ask = ScriptedAsk("yes")
    h: Harness = await make(ask, AskingPolicy())
    await h.feed(h.svc.engine.stream_added, Stream(5, "play", "vlc", 20, "VLC"))
    reply = FakeReply()
    task = asyncio.ensure_future(h.svc.on_listen(Request("listen", {"on": True, "follow": True}, None), reply))  # type: ignore[arg-type]
    await h.until(lambda: sum(1 for ev, _f in reply.sent if ev == "line") == 2)
    lines = [f for ev, f in reply.sent if ev == "line"]
    assert {x["speaker"] for x in lines} == {"others"}
    assert reply.sent[0] == ("say", {"text": "Listening to vlc. Ctrl+C closes this screen; 'jarvis listen off' stops."})
    off = await h.svc.on_listen(Request("listen", {"on": False}, None), FakeReply())  # type: ignore[arg-type]
    assert off == {"message": "Stopped listening to vlc."}
    assert await asyncio.wait_for(task, 5) == {"message": "Stopped listening to vlc."}
    # the offer question shows in the terminal that ran jarvis listen, not in a notification
    assert reply.asked == ["listen to vlc"] and ask.questions == []


async def test_listen_tool_read_and_stop_are_free(make: Any) -> None:
    ask = ScriptedAsk()
    await make(ask, AskingPolicy())
    with runtime.using_request(RequestContext(origin="cli")):  # type: ignore[arg-type]
        result = await tools.call("listen", {"action": "read"})
        assert result.ok and result.text.startswith("not listening")
        result = await tools.call("listen", {"action": "start"})
        assert not result.ok and "no app is playing" in result.reason
    assert ask.questions == []


class ListPolicy(AskingPolicy):
    """Policy with the end-of-meeting list approval (policy K04's Engine.approve_list)."""

    def __init__(self) -> None:
        super().__init__()
        self.lists: list[tuple[str, list[Action], bool]] = []

    async def approve_list(self, title: str, items: list[Action], ctx: RequestContext, *, meeting: bool = False) -> str:
        self.lists.append((title, items, meeting))
        return "tok123"

    async def change_mode(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        raise NotImplementedError

    async def change_app(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        raise NotImplementedError


async def test_end_of_meeting_list_goes_through_policy_list_approval(make: Any) -> None:
    ask = ScriptedAsk("yes", "no")  # offer, your voice (no: only the app is recorded)
    policy = ListPolicy()
    h: Harness = await make(ask, policy)
    await h.call()
    await h.until(lambda: len(h.of(CaptureLineAdded)) == 2)
    await h.feed(h.svc.engine.stream_removed, "rec", 2)
    await h.tick()
    await h.tick(3.1)
    await h.until(lambda: bool(h.brain.submits))
    title, items, meeting = policy.lists[0]
    assert meeting and title == "Save the minutes to Outline and the tasks to Plane?"
    assert [a.summary for a in items] == [
        'Save the minutes "Sprint" to Outline',
        "Create in Plane: Write the report — Bruno (2027-01-08)",
    ]
    # the token goes to core out of band, never into Claude's text, where the transcript could steer it
    assert h.brain.submits[0][1]["accepted_offer"] == ACCEPTED
    assert h.brain.submits[0][1]["approved"] == "tok123"
    assert "tok123" not in h.brain.submits[0][0]


async def test_a_finished_save_turn_that_wrote_nothing_keeps_the_30_day_deletion(make: Any) -> None:
    ask = ScriptedAsk("yes", "no", "yes")  # offer, your voice, save the list
    h: Harness = await make(ask, AskingPolicy())
    h.brain.outcomes = [  # a read, and writes refused or failed
        ToolOutcome("mcp", "outline", Category.READ, True),
        ToolOutcome("mcp", "outline", Category.SEND_CHANGE, False),
        ToolOutcome("mcp", "plane", Category.SEND_CHANGE, False),
    ]
    await h.call()
    await h.until(lambda: len(h.of(CaptureLineAdded)) == 2)
    await h.feed(h.svc.engine.stream_removed, "rec", 2)
    await h.tick()
    await h.tick(3.1)
    await h.until(lambda: any("not saved" in e.text for e in h.of(Say)))
    capture_id = h.of(CaptureEnded)[0].capture_id
    saved = await h.svc.audio_fn(
        lambda: h.svc.engine.store.conn.execute("SELECT saved_to FROM captures WHERE id=?", (capture_id,)).fetchone()[0]
    )
    assert saved is None


async def test_meet_window_is_read_only_after_policy_allows_it(make: Any) -> None:
    class SitePolicy(AskingPolicy):
        def __init__(self) -> None:
            super().__init__()
            self.looks: list[Action] = []

        async def authorize(self, action: Action, ctx: RequestContext) -> Verdict:
            if action.tool == "look":
                self.looks.append(action)
                return Verdict(False, Decision.REFUSED, "site:blocked", reason="blocked site")
            return await super().authorize(action, ctx)

    policy = SitePolicy()
    h: Harness = await make(ScriptedAsk(), policy)
    meet = WindowInfo("w1", "firefox", "Meet - abc", pid=10)
    reads: list[Any] = []

    class Desk:
        async def window(self, query: Any = None) -> Any:
            return meet

        async def look(self, *args: Any, **kwargs: Any) -> Any:
            reads.append(args)
            raise AssertionError("a refused window is never read")

    h.svc.meet._desktop = lambda: Desk()
    assert await h.svc.meet.window("firefox") is None
    assert await h.svc.meet.window("firefox") is None  # cached for 10 s, and the verdict per window
    assert len(policy.looks) == 1 and policy.looks[0].window == "w1" and reads == []


async def test_one_yes_covers_the_save_turn_with_the_real_policy(jpaths: Paths) -> None:
    from linux_jarvis.policy.engine import Engine as PolicyEngineImpl

    ask = ScriptedAsk("yes")  # the one yes for the whole list; any later question is a "no"
    policy = PolicyEngineImpl(jpaths)
    policy.load()
    items = [Action("mcp", Category.SEND_CHANGE, 'Save the minutes "Sprint" to Outline', app="outline")]
    token = await policy.approve_list("Save?", items, RequestContext(origin="offer", ask=ask), meeting=True)  # type: ignore[arg-type]
    assert token
    # The save turn as core runs it: its own turn id, someone else's text already read.
    turn = RequestContext(origin="offer", ask=ask, turn_id=7, external_text=True)  # type: ignore[arg-type]
    # Core stamps the list token on every action of the save turn (tools.runtime.approving).
    write = Action(
        "mcp",
        Category.SEND_CHANGE,
        "outline: documents.create",
        details={"server": "outline", "mcp_tool": "documents.create", "approved": token},
    )
    verdict = await policy.authorize(write, turn)
    assert verdict.allowed and len(ask.questions) == 1
