"""mode, apps, log and undo through the real daemon and socket (policy subsystem only)."""

from __future__ import annotations

import asyncio
import subprocess
import sys
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import pytest

from linux_jarvis import daemon, errors, protocol
from linux_jarvis.paths import Paths
from linux_jarvis.policy import ask as asking
from linux_jarvis.policy.engine import Engine
from linux_jarvis.policy.types import Action, Category, Decision, Mode, Origin, Outcome, RequestContext
from linux_jarvis.subsystem import SubsystemState

from .helpers import Channel, FakeConfirmer


class FakeLockWatch:
    """org.gnome.ScreenSaver stand-in: answers ``answer`` once ``gate`` is set."""

    answer: bool | None = False
    gate: asyncio.Event | None = None

    def __init__(self, on_change: Callable[[bool], None]) -> None:
        self.on_change = on_change

    async def start(self) -> None:
        if FakeLockWatch.gate is not None:
            await FakeLockWatch.gate.wait()
        if FakeLockWatch.answer is not None:
            self.on_change(FakeLockWatch.answer)

    async def stop(self) -> None:
        pass


@pytest.fixture(autouse=True)
def no_real_screensaver(monkeypatch: pytest.MonkeyPatch) -> None:
    """Never ask the live desktop's screen saver from tests."""
    from linux_jarvis.policy import service

    FakeLockWatch.answer, FakeLockWatch.gate = False, None
    monkeypatch.setattr(service, "ScreenLockWatch", FakeLockWatch)


@pytest.fixture
async def running(jpaths: Paths, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[tuple[daemon.Daemon, FakeConfirmer]]:
    confirmer = FakeConfirmer()
    monkeypatch.setattr(asking, "DesktopConfirmer", lambda: confirmer)
    monkeypatch.setattr(daemon, "SUBSYSTEMS", (("policy", "linux_jarvis.policy.service"),))
    for var in ("LC_ALL", "LC_MESSAGES", "LANGUAGE"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("LANG", "C")  # the daemon picks the language from the locale; tests use en
    d = daemon.Daemon(jpaths)
    task = asyncio.ensure_future(d.run())
    for _ in range(300):
        rec = d.ctx.subsystems.get("policy")
        if rec and rec.state == SubsystemState.RUNNING and jpaths.socket.exists():
            break
        await asyncio.sleep(0.01)
    yield d, confirmer
    d.request_shutdown("test")
    assert await asyncio.wait_for(task, 5) == 0


async def call(cmd: str, **args: Any) -> Any:
    return await asyncio.to_thread(protocol.call, cmd, **args)


async def test_mode_tightens_at_once_and_loosening_waits_for_the_click(
    running: tuple[daemon.Daemon, FakeConfirmer], jpaths: Paths
) -> None:
    d, confirmer = running
    engine = d.ctx.policy
    assert isinstance(engine, Engine)
    out = await call("mode", mode="careful")
    assert engine.state.mode is Mode.CAREFUL and "Careful" in out["message"]
    out = await call("mode", mode="auto", for_seconds=3600)
    assert out["pending"] and engine.state.mode is Mode.CAREFUL
    await confirmer.click(True)
    assert engine.state.mode is Mode.AUTO and engine.state.mode_before is Mode.CAREFUL
    status = await call("status")
    assert status["rows"]["mode"]["text"].startswith("Autonomous until")


async def test_loosening_from_a_descendant_of_the_daemon_is_refused(
    running: tuple[daemon.Daemon, FakeConfirmer], jpaths: Paths
) -> None:
    # The client runs as a child of this process, which is the daemon here: the server
    # classifies it as "descendant", the same check that catches a setsid'd command.
    code = "from linux_jarvis import protocol; print(protocol.call('mode', mode='auto'))"
    proc = await asyncio.to_thread(
        subprocess.run, [sys.executable, "-c", code], capture_output=True, text=True, timeout=20
    )
    assert proc.returncode != 0 and "Loosening permissions is refused" in proc.stderr
    assert not running[1].shown


async def test_apps_list_and_set(running: tuple[daemon.Daemon, FakeConfirmer], jpaths: Paths) -> None:
    out = await call("apps", action="set", name="whatsapp", permission="blocked")
    assert "blocked" in out["message"]
    listing = await call("apps")
    assert listing["apps"] == {"whatsapp": "blocked"} and listing["mode"] == "balanced"
    out = await call("apps", action="set", name="whatsapp", permission="allowed")
    assert out["pending"] and (await call("apps"))["confirming"]
    with pytest.raises(errors.JarvisError):
        await call("apps", action="set", name="x", permission="maybe")


async def test_log_follow_streams_a_recorded_action(running: tuple[daemon.Daemon, FakeConfirmer]) -> None:
    d, _ = running
    lines: list[str] = []
    ready = asyncio.Event()
    loop = asyncio.get_running_loop()

    def follow() -> None:
        with protocol.Client(timeout=10) as client:
            client.send(protocol.request("log", follow=True))
            loop.call_soon_threadsafe(ready.set)
            while (msg := client.read()) is not None:
                if msg.get("ev") == "log":
                    lines.append(msg["line"])
                    if "read" in msg["line"]:
                        client.send(protocol.CANCEL)
                if msg.get("ev") == "done":
                    return

    thread = asyncio.ensure_future(asyncio.to_thread(follow))
    await ready.wait()
    await asyncio.sleep(0.2)
    c = RequestContext(origin=Origin.CLI, ask=Channel())
    action = Action("look", Category.READ, "read firefox, “Inbox - Gmail”")
    verdict = await d.ctx.policy.authorize(action, c)
    await d.ctx.policy.record(action, verdict, Outcome(True), c)
    await asyncio.wait_for(thread, 10)
    assert any("read" in ln and "Inbox - Gmail" in ln for ln in lines)
    assert any("Inbox" in ln for ln in (await call("log"))["lines"])


async def test_undo_restores_an_edited_file(
    running: tuple[daemon.Daemon, FakeConfirmer], jpaths: Paths, tmp_path: Path
) -> None:
    d, _ = running
    target = tmp_path / "notes.txt"
    target.write_text("after")
    copy = jpaths.undo_dir / "1-notes.txt"
    copy.write_text("before")
    c = RequestContext(origin=Origin.CLI, ask=Channel())
    action = Action("run", Category.EDIT, f"edit {target.name}")
    verdict = await d.ctx.policy.authorize(action, c)
    await d.ctx.policy.record(action, verdict, Outcome(True, undo={"restore": str(copy), "to": str(target)}), c)
    out = await call("undo")
    assert out["undone"] and target.read_text() == "before"
    assert (await call("undo"))["message"] == "Nothing to undo."


async def test_sent_message_says_it_has_no_undo(running: tuple[daemon.Daemon, FakeConfirmer]) -> None:
    d, _ = running
    c = RequestContext(origin=Origin.CLI, ask=Channel("yes"))
    action = Action("act", Category.SEND_CHANGE, "send the e-mail to ana@example.com")
    verdict = await d.ctx.policy.authorize(action, c)
    await d.ctx.policy.record(action, verdict, Outcome(True, "sent the e-mail"), c)
    out = await call("undo")
    assert not out["undone"] and "cannot be called back" in out["message"]


async def test_first_run_batch_and_later_batches(running: tuple[daemon.Daemon, FakeConfirmer]) -> None:
    _, confirmer = running
    out = await call(
        "apps",
        action="set",
        apps={"firefox": "allowed", "whatsapp": "on_request", "bitwarden": "blocked"},
        sites={"meubanco.com.br": "blocked"},
        first_run=True,
    )
    assert not out.get("pending") and not confirmer.shown
    listing = await call("apps")
    assert listing["apps"] == {"bitwarden": "blocked", "firefox": "allowed", "whatsapp": "on_request"}
    out = await call("apps", action="set", apps={"firefox": "blocked", "whatsapp": "allowed"}, first_run=True)
    assert out["pending"] and len(confirmer.shown) == 1  # not pristine any more: the click is needed
    assert (await call("apps"))["apps"]["firefox"] == "blocked"  # the tightening applied at once
    await confirmer.click(True)
    assert (await call("apps"))["apps"]["whatsapp"] == "allowed"


# --------------------------------------------------------------------------- wave 3 follow-ups


async def test_undo_of_a_forget_says_it_cannot_be_restored(running: tuple[daemon.Daemon, FakeConfirmer]) -> None:
    d, _ = running
    c = RequestContext(origin=Origin.CLI, ask=Channel("yes"))
    action = Action("forget", Category.EDIT, "forget m17")
    verdict = await d.ctx.policy.authorize(action, c)
    await d.ctx.policy.record(action, verdict, Outcome(True), c)
    out = await call("undo")
    assert not out["undone"] and "cannot be restored" in out["message"] and "memory" in out["message"]


async def test_undo_applies_shell_steps_through_the_run_tool(
    running: tuple[daemon.Daemon, FakeConfirmer], jpaths: Paths, tmp_path: Path
) -> None:
    from tests import fakes

    d, _ = running
    d.ctx.backends.register("shell", fakes.FakeShell())
    fakes.calls.clear()
    copy = jpaths.undo_dir / "20261228-1-1" / "0-notes.txt"
    copy.parent.mkdir(parents=True)
    copy.write_text("before")
    steps = [{"restore": str(copy), "to": str(tmp_path / "notes.txt")}, {"trash": str(tmp_path / "new")}]
    c = RequestContext(origin=Origin.CLI, ask=Channel())
    action = Action("run", Category.EDIT, "run make-notes")
    verdict = await d.ctx.policy.authorize(action, c)
    await d.ctx.policy.record(action, verdict, Outcome(True, undo={"steps": steps, "complete": True}), c)
    out = await call("undo")
    assert out["undone"] and "2" in out["message"], out
    assert [cmd for kind, cmd in fakes.calls if kind == "shell.run"] == [
        f"cp -pf -- {copy} {tmp_path}/notes.txt",
        f"gio trash {tmp_path}/new",
    ]
    lines = (await call("log"))["lines"]
    assert sum("gio trash" in ln for ln in lines) == 1  # each step is in the log, decided by policy
    # The steps are part of the undo: the next undo does not undo them, nor the same action.
    assert (await call("undo"))["message"] == "Nothing to undo."


async def test_waiting_row_counts_new_app_windows_until_the_answer(
    running: tuple[daemon.Daemon, FakeConfirmer],
) -> None:
    from linux_jarvis.core.events import AppWindowOpened
    from linux_jarvis.policy.types import AppPermission

    d, _ = running
    service = d.ctx.subsystems["policy"].instance
    assert service is not None
    d.ctx.bus.post(AppWindowOpened(app="com.figma.Desktop", title="Figma", window_id="w1", is_new=True))
    d.ctx.bus.post(AppWindowOpened(app="code", title="x", window_id="w2"))  # not new: not counted
    await d.ctx.bus.drain()
    waiting = service.status().rows["waiting"]
    assert "com.figma.Desktop" in waiting.text and "code" not in waiting.text
    assert (await call("apps"))["pending"] == ["com.figma.Desktop"]
    engine = d.ctx.policy
    assert isinstance(engine, Engine)
    await engine.change_app("com.figma.Desktop", AppPermission.ON_REQUEST, clicked=True)
    assert "com.figma.Desktop" not in service.status().rows["waiting"].text
    assert (await call("apps"))["pending"] == []


@pytest.fixture
def aged_log(jpaths: Paths) -> Paths:
    """Before the daemon starts: privacy keeps 90 days, and one action is 40 days old."""
    import time

    from linux_jarvis.policy.log import ActionLog

    jpaths.ensure()
    jpaths.config_file.write_text("[privacy]\nkeep_conversations_days = 90\n")
    old = ActionLog(jpaths.db_file, clock=lambda: time.time() - 40 * 86400)
    old.insert(
        turn_id=None,
        tool="run",
        app=None,
        category=Category.EDIT,
        decision=Decision.AUTO,
        decided_by="mode",
        summary="old edit",
        undo=None,
        ok=True,
    )
    old.close()
    return jpaths


async def test_actions_stay_as_long_as_the_privacy_setting(
    aged_log: Paths, running: tuple[daemon.Daemon, FakeConfirmer]
) -> None:
    """The start-up purge reads privacy.keep_conversations_days like memory does (plan 2411)."""
    engine = running[0].ctx.policy
    assert isinstance(engine, Engine)
    row = engine.log.get(1)
    assert row is not None and row.summary == "old edit"  # a fixed 30 days deleted it


@pytest.fixture
def lock_answer_waits() -> asyncio.Event:
    """Must come before ``running``: the screen saver answers "locked" only when set."""
    FakeLockWatch.answer, FakeLockWatch.gate = True, asyncio.Event()
    return FakeLockWatch.gate


async def test_policy_asks_the_screen_saver_and_voice_waits_until_it_answers(
    lock_answer_waits: asyncio.Event, running: tuple[daemon.Daemon, FakeConfirmer]
) -> None:
    """Without the watch subsystem nobody posts ScreenLocked (plan 1115-1117)."""
    engine = running[0].ctx.policy
    assert isinstance(engine, Engine) and engine.locked is None
    look = Action("look", Category.READ, "read the window")
    voice = await engine.authorize(look, RequestContext(origin=Origin.VOICE, ask=Channel()))
    assert not voice.allowed and voice.decided_by == "locked"
    lock_answer_waits.set()
    for _ in range(100):
        if engine.locked is not None:
            break
        await asyncio.sleep(0.01)
    assert engine.locked is True
