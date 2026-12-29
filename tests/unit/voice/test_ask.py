"""Question channels on a private session bus: notification buttons, a spoken answer, timeout.

A throwaway ``dbus-daemon`` with a fake org.freedesktop.Notifications stands in for GNOME;
the user's real bus and screen are never touched.
"""

from __future__ import annotations

import asyncio
import shutil
import subprocess
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Annotated, Any

import pytest
from dbus_fast.aio import MessageBus
from dbus_fast.annotations import DBusDict, DBusInt32, DBusSignature, DBusStr, DBusUInt32
from dbus_fast.service import ServiceInterface, dbus_method, dbus_signal

from linux_jarvis.audio import ask, service
from linux_jarvis.policy.types import NO_ANSWER, Answer, Question

StrList = Annotated[list[str], DBusSignature("as")]

pytestmark = pytest.mark.skipif(shutil.which("dbus-daemon") is None, reason="dbus-daemon missing")


class FakeNotifications(ServiceInterface):
    def __init__(self) -> None:
        super().__init__("org.freedesktop.Notifications")
        self.sent: list[dict[str, Any]] = []
        self.closed: list[int] = []
        self.shown = asyncio.Event()

    @dbus_method()
    def Notify(
        self,
        app: DBusStr,
        rid: DBusUInt32,
        icon: DBusStr,
        summary: DBusStr,
        body: DBusStr,
        actions: StrList,
        hints: DBusDict,
        t: DBusInt32,
    ) -> DBusUInt32:
        self.sent.append(
            {"summary": summary, "body": body, "actions": actions, "urgency": hints["urgency"].value, "t": t}
        )
        self.shown.set()
        return len(self.sent)

    @dbus_method()
    def CloseNotification(self, nid: DBusUInt32):  # no reply body (dbus-fast reads None as no signature)
        self.closed.append(nid)

    @dbus_signal()
    def ActionInvoked(self, nid: int, key: str) -> Annotated[list[Any], DBusSignature("us")]:
        return [nid, key]

    @dbus_signal()
    def NotificationClosed(self, nid: int, reason: int) -> Annotated[list[Any], DBusSignature("uu")]:
        return [nid, reason]


@pytest.fixture
def private_bus(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    address = f"unix:path={tmp_path}/bus"
    proc = subprocess.Popen(
        ["dbus-daemon", "--session", "--nofork", "--nopidfile", f"--address={address}", "--print-address=1"],
        stdout=subprocess.PIPE,
        text=True,
    )
    assert proc.stdout is not None
    proc.stdout.readline()  # ready
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", address)  # the voice channel uses the default bus
    yield address
    proc.terminate()
    proc.wait(5)


@pytest.fixture
async def server(private_bus: str) -> AsyncIterator[FakeNotifications]:
    bus = await MessageBus(bus_address=private_bus).connect()
    fake = FakeNotifications()
    bus.export("/org/freedesktop/Notifications", fake)
    await bus.request_name("org.freedesktop.Notifications")
    yield fake
    bus.disconnect()


QUESTION = Question("Send the e-mail?", {"To": "ana@example.com", "Body": "<b>oi</b> & tchau"}, timeout=5.0)


async def test_a_click_answers_and_the_buttons_carry_the_real_fields(
    private_bus: str, server: FakeNotifications
) -> None:
    task = asyncio.ensure_future(ask.NotificationAsk(private_bus).ask(QUESTION))
    await asyncio.wait_for(server.shown.wait(), 3)
    sent = server.sent[0]
    assert sent["summary"] == "Send the e-mail?" and sent["actions"] == ["yes", "Yes", "no", "No"]
    assert sent["body"] == "To: ana@example.com\nBody: &lt;b&gt;oi&lt;/b&gt; &amp; tchau"
    assert sent["urgency"] == 1 and sent["t"] == 5000
    server.ActionInvoked(1, "yes")
    assert await asyncio.wait_for(task, 3) == Answer("yes")


async def test_no_answer_in_time_is_no_and_the_notification_is_closed(
    private_bus: str, server: FakeNotifications
) -> None:
    q = Question("Install it?", timeout=0.3, urgent=True)
    answer = await asyncio.wait_for(ask.NotificationAsk(private_bus).ask(q), 3)
    assert answer == NO_ANSWER and answer.timed_out
    assert server.sent[0]["urgency"] == 2 and server.closed == [1]


async def test_a_dismissed_notification_is_no(private_bus: str, server: FakeNotifications) -> None:
    task = asyncio.ensure_future(ask.NotificationAsk(private_bus).ask(QUESTION))
    await asyncio.wait_for(server.shown.wait(), 3)
    server.NotificationClosed(1, 2)
    assert await asyncio.wait_for(task, 3) == NO_ANSWER


async def test_without_a_notification_server_the_answer_is_no(private_bus: str) -> None:
    q = Question("Send?", timeout=1.0)
    assert await asyncio.wait_for(ask.NotificationAsk(private_bus).ask(q), 3) == NO_ANSWER


async def test_voice_question_is_answered_by_a_spoken_yes(server: FakeNotifications) -> None:
    svc = service.VoiceSubsystem()  # no voice loaded: the notification still shows the question
    task = asyncio.ensure_future(service.VoiceAsk(svc).ask(QUESTION))
    await asyncio.wait_for(server.shown.wait(), 3)
    assert svc.question is not None
    svc.answer_question("yes")
    assert await asyncio.wait_for(task, 3) == Answer("yes")
    assert svc.question is None and server.closed == [1]  # answered aloud: the buttons go away


async def test_voice_countdown_no_means_cancel_and_a_click_still_works(server: FakeNotifications) -> None:
    svc = service.VoiceSubsystem()
    countdown = Question("Sending in 10 s", options=("cancel", "go"), timeout=5.0)
    task = asyncio.ensure_future(service.VoiceAsk(svc).ask(countdown))
    await asyncio.wait_for(server.shown.wait(), 3)
    assert server.sent[0]["actions"] == ["cancel", "Cancel", "go", "Do it now"]
    svc.answer_question("no")
    assert await asyncio.wait_for(task, 3) == Answer("cancel")
    server.shown.clear()
    task = asyncio.ensure_future(service.VoiceAsk(svc).ask(QUESTION))
    await asyncio.wait_for(server.shown.wait(), 3)
    server.ActionInvoked(2, "no")
    assert await asyncio.wait_for(task, 3) == Answer("no")
    svc.answer_question("yes")  # too late: no question open, nothing happens
    assert svc.question is None


def test_spoken_answers_map_to_the_question_options() -> None:
    assert ask.option_for("yes", ("yes", "no")) == "yes"
    assert ask.option_for("yes", ("cancel", "go")) == "go"
    assert ask.option_for("no", ("cancel", "go")) == "cancel"
    assert ask.option_for("yes", ("allow", "block")) is None  # no spoken form: buttons only
    assert ask.answer_for("maybe", ("yes", "no")) == NO_ANSWER
