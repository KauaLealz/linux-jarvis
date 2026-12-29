from __future__ import annotations

import asyncio
import shutil
import subprocess
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Annotated, Any

import pytest
from dbus_fast.annotations import DBusSignature
from dbus_fast.service import ServiceInterface, method

from linux_jarvis import errors, tools
from linux_jarvis.config import Config
from linux_jarvis.core.events import EventBus, GLibLoop, Resumed, ScreenLocked, ThreadLoop
from linux_jarvis.paths import Paths
from linux_jarvis.policy.types import Category, Origin, RequestContext, StubPolicy
from linux_jarvis.protocol import PeerInfo
from linux_jarvis.schedule import lock, wake
from linux_jarvis.schedule import service as service_mod
from linux_jarvis.schedule.briefs import MORNING_ID
from linux_jarvis.server import CommandRegistry, Request
from linux_jarvis.subsystem import DaemonContext
from linux_jarvis.tools import runtime
from linux_jarvis.tools.backends import Backends
from tests.unit.schedule.conftest import FakeNotifier

ME = PeerInfo(pid=1, uid=1000, gid=1000, cgroup="", from_jarvis=False)
JARVIS_TERMINAL = PeerInfo(pid=2, uid=1000, gid=1000, cgroup="", from_jarvis=True, reason="terminal-unit")


@pytest.fixture(autouse=True)
def no_system_bus(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DBUS_SYSTEM_BUS_ADDRESS", "unix:path=/nonexistent/system_bus_socket")
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", "unix:path=/nonexistent/session_bus_socket")


def make_ctx(p: Paths, bus: EventBus) -> DaemonContext:
    return DaemonContext(
        paths=p,
        config=Config.load(p.config_file),
        bus=bus,
        commands=CommandRegistry(),
        glib=GLibLoop(),
        audio_loop=ThreadLoop("audio"),
        backends=Backends(),
    )


@pytest.fixture
async def running(jpaths: Paths, bus: EventBus) -> AsyncIterator[tuple[service_mod.ScheduleService, DaemonContext]]:
    jpaths.config_file.write_text('[schedule]\nmorning_summary = "08:00"\n')
    ctx = make_ctx(jpaths, bus)
    svc = service_mod.ScheduleService(notifier=FakeNotifier())
    await svc.start(ctx)
    yield svc, ctx
    await svc.stop()


async def call(ctx: DaemonContext, peer: PeerInfo = ME, **args: Any) -> Any:
    handler = ctx.commands._handlers["reminders"]
    return await handler(Request("reminders", args, peer), None)  # type: ignore[arg-type]


async def test_service_registers_backend_command_and_status(running: Any) -> None:
    svc, ctx = running
    assert ctx.backends.is_built("schedule")
    assert "reminders" in ctx.commands._handlers
    st = svc.status()
    assert st.rows["reminders"].text == "none"  # the morning summary from config.toml is not a reminder
    assert ctx.backends.schedule.scheduler.get_job(MORNING_ID) is not None
    checks = await svc.doctor_check()
    names = {c.name: c.ok for c in checks}
    assert names["Reminders file"] is True
    assert names["Suspend and resume signal"] is False  # no system bus in tests
    assert names["Screen lock state"] is False  # no session bus either


async def test_reminders_command_lists_and_cancels(running: Any) -> None:
    _svc, ctx = running
    await ctx.backends.schedule.add(when="in 1h", do="call Ana", repeat=None)
    listed = await call(ctx)
    assert [r["id"] for r in listed["reminders"]] == ["r1"]
    assert "call Ana" in listed["message"]
    with pytest.raises(errors.JarvisError) as refused:
        await call(ctx, JARVIS_TERMINAL, action="cancel", id="r1")
    assert refused.value.code == "from_jarvis"
    assert (await call(ctx, action="cancel", id="r1"))["cancelled"] == "r1"
    with pytest.raises(errors.JarvisError):
        await call(ctx, action="cancel", id="r1")
    with pytest.raises(errors.JarvisError):
        await call(ctx, action="explode")


async def test_bad_morning_option_shows_in_doctor(jpaths: Paths, bus: EventBus) -> None:
    jpaths.config_file.write_text('[schedule]\nmorning_summary = "8 o\'clock"\n')
    ctx = make_ctx(jpaths, bus)
    svc = service_mod.ScheduleService(notifier=FakeNotifier())
    await svc.start(ctx)
    try:
        bad = [c for c in await svc.doctor_check() if c.name == "Morning summary"]
        assert bad and not bad[0].ok and "08:00" in bad[0].detail and str(jpaths.config_file) in bad[0].fix
    finally:
        await svc.stop()


async def test_lock_events_and_resume_reach_the_backend(running: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    svc, ctx = running
    ctx.bus.post(ScreenLocked(locked=True))
    await ctx.bus.drain()
    assert svc.schedule.locked
    woke: list[bool] = []
    monkeypatch.setattr(svc.schedule, "wakeup", lambda: woke.append(True))
    svc._resume_seen(True)  # logind said "resumed": the event goes to everyone, and wakes us
    await ctx.bus.drain()
    svc._resume_seen(False)  # clock jump: only the scheduler
    ctx.bus.post(Resumed())
    await ctx.bus.drain()
    assert woke == [True, True, True]


async def test_clock_jump_triggers_resume(monkeypatch: pytest.MonkeyPatch) -> None:
    wall = [1000.0]
    mono = [50.0]
    monkeypatch.setattr(wake, "TICK", 0.01)
    monkeypatch.setattr(wake, "_wall", lambda: wall[0])
    monkeypatch.setattr(wake, "_mono", lambda: mono[0])
    seen: list[bool] = []
    watch = wake.SleepWatch(seen.append)
    task = asyncio.ensure_future(watch._clock_tick())
    await asyncio.sleep(0.03)
    assert seen == []
    wall[0] += 3600  # one hour asleep: the wall clock moved, the monotonic one did not
    await asyncio.sleep(0.03)
    task.cancel()
    assert seen and seen[0] is False


@pytest.fixture
def private_bus(tmp_path: Path) -> Iterator[str]:
    if not shutil.which("dbus-daemon"):
        pytest.skip("dbus-daemon is not installed")
    sock = tmp_path / "bus"
    proc = subprocess.Popen(
        ["dbus-daemon", "--session", "--nofork", "--nopidfile", f"--address=unix:path={sock}"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        for _ in range(100):
            if sock.exists():
                break
            import time

            time.sleep(0.02)
        yield f"unix:path={sock}"
    finally:
        proc.terminate()
        proc.wait(5)


async def test_logind_prepare_for_sleep_false_means_resumed(private_bus: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """A private bus stands in for the system bus; a stand-in logind emits the signal."""
    from dbus_fast import Message, MessageType
    from dbus_fast.aio import MessageBus

    monkeypatch.setenv("DBUS_SYSTEM_BUS_ADDRESS", private_bus)
    seen: list[bool] = []
    watch = wake.SleepWatch(seen.append)
    await watch.start()
    assert watch.listening
    logind = await MessageBus(bus_address=private_bus).connect()
    for going_to_sleep in (True, False):
        logind.send(
            Message(
                message_type=MessageType.SIGNAL,
                path=wake.LOGIND_PATH,
                interface=wake.LOGIND_IFACE,
                member="PrepareForSleep",
                signature="b",
                body=[going_to_sleep],
            )
        )
    for _ in range(50):
        if seen:
            break
        await asyncio.sleep(0.02)
    logind.disconnect()
    await watch.stop()
    assert seen == [True]  # only the "woke up" signal counts


async def test_schedule_tool_end_to_end(running: Any) -> None:
    """The schedule tool through the policy gate, against the real backend."""
    _svc, ctx = running
    ctx.set_policy(StubPolicy(allow={Category.READ, Category.EDIT}))
    runtime.install(ctx)
    try:
        with runtime.using_request(RequestContext(origin=Origin.CLI, turn_id=7)):
            added = await tools.call("schedule", {"action": "add", "when": "amanhã às 8h", "do": "call Ana"})
            assert added.ok and "call Ana" in added.text and "T08:00" in added.text
            listed = await tools.call("schedule", {"action": "list"})
            assert "r1" in listed.text and "morning summary" not in listed.text
            bad = await tools.call("schedule", {"action": "add", "when": "someday", "do": "x"})
            assert not bad.ok and "15:00" in bad.to_text()  # the fix is in the answer
            gone = await tools.call("schedule", {"action": "cancel", "id": "r1"})
            assert gone.ok and "cancelled" in gone.text
            again = await tools.call("schedule", {"action": "cancel", "id": "r1"})
            assert not again.ok
    finally:
        runtime.install(None)


async def test_schedule_tool_keeps_the_external_text_mark(running: Any) -> None:
    """A reminder added after reading someone else's text keeps the mark for its run."""
    _svc, ctx = running
    ctx.set_policy(StubPolicy(allow={Category.READ, Category.EDIT}))
    runtime.install(ctx)
    try:
        with runtime.using_request(RequestContext(origin=Origin.CLI, turn_id=7, external_text=True)):
            assert (await tools.call("schedule", {"action": "add", "when": "in 1h", "do": "send x to y"})).ok
        with runtime.using_request(RequestContext(origin=Origin.CLI, turn_id=8)):
            assert (await tools.call("schedule", {"action": "add", "when": "in 1h", "do": "call Ana"})).ok
    finally:
        runtime.install(None)
    jobs = {j.id: j.kwargs for j in ctx.backends.schedule.scheduler.get_jobs()}
    assert jobs["r1"].get("external") == "1" and "external" not in jobs["r2"]


async def test_after_download_arms_the_watch_once(running: Any) -> None:
    """L2: "me avisa quando o download acabar" reaches watch as WatchFor, not a time job."""
    from linux_jarvis.core.events import WatchFor
    from tests.unit.schedule.conftest import Recorder

    _svc, ctx = running
    seen = Recorder(ctx.bus)
    ctx.set_policy(StubPolicy(allow={Category.READ, Category.EDIT}))
    runtime.install(ctx)
    try:
        with runtime.using_request(RequestContext(origin=Origin.CLI, turn_id=9)):
            armed = await tools.call("schedule", {"action": "add", "when": "After download", "do": "O PDF chegou."})
            listed = await tools.call("schedule", {"action": "list"})
    finally:
        runtime.install(None)
    await asyncio.sleep(0)
    assert armed.ok and "Downloads" in armed.text
    assert seen.of(WatchFor) == [WatchFor(kind="download", note="O PDF chegou.", turn_id=9, at=seen.of(WatchFor)[0].at)]
    assert listed.text == "no reminders"


async def test_boot_delivery_waits_for_daemon_ready(jpaths: Paths, bus: EventBus) -> None:
    """A reminder missed while the PC was off must reach voice and core, which start after us."""
    from linux_jarvis.core.events import DaemonReady, ReminderDue, SubsystemStateChanged
    from linux_jarvis.schedule.store import Schedule
    from tests.unit.schedule.conftest import Recorder

    old = Schedule(db=jpaths.schedule_db, bus=bus, backends=Backends(), notifier=FakeNotifier())
    old.start()
    await old.add(when="in 1s", do="call Ana", repeat=None)
    await old.stop()
    await asyncio.sleep(1.5)

    ctx = make_ctx(jpaths, bus)
    rec = Recorder(bus)
    svc = service_mod.ScheduleService(notifier=FakeNotifier())
    await svc.start(ctx)
    try:
        bus.post(SubsystemStateChanged(name="voice", state="running"))  # a state change is not enough
        await asyncio.sleep(0.2)
        await bus.drain()
        assert rec.of(ReminderDue) == []
        bus.post(DaemonReady())
        await asyncio.sleep(0.2)
        await bus.drain()
        assert [d.text for d in rec.of(ReminderDue)] == ["call Ana"]
    finally:
        await svc.stop()


async def test_boot_delivery_resumes_anyway_after_the_wait(
    jpaths: Paths, bus: EventBus, monkeypatch: pytest.MonkeyPatch
) -> None:
    from apscheduler.schedulers.base import STATE_PAUSED, STATE_RUNNING

    monkeypatch.setattr(service_mod, "READY_WAIT", 0.05)
    svc = service_mod.ScheduleService(notifier=FakeNotifier())
    await svc.start(make_ctx(jpaths, bus))
    try:
        assert svc.schedule is not None and svc.schedule.scheduler.state == STATE_PAUSED
        await asyncio.sleep(0.15)
        assert svc.schedule.scheduler.state == STATE_RUNNING
    finally:
        await svc.stop()


async def test_morning_summary_is_off_by_default(jpaths: Paths, bus: EventBus) -> None:
    """No [schedule] section in config.toml: Config's default "off" applies."""
    svc = service_mod.ScheduleService(notifier=FakeNotifier())
    await svc.start(make_ctx(jpaths, bus))
    try:
        assert svc.schedule is not None and svc.schedule.scheduler.get_job(MORNING_ID) is None
        assert not [c for c in await svc.doctor_check() if c.name == "Morning summary"]
    finally:
        await svc.stop()


class Saver(ServiceInterface):
    """Stand-in for gnome-shell's org.gnome.ScreenSaver."""

    def __init__(self) -> None:
        super().__init__(lock.IFACE)
        self.active = True

    @method()
    def GetActive(self) -> Annotated[bool, DBusSignature("b")]:
        return self.active


async def test_screen_lock_watch_asks_gnome_screensaver(private_bus: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """A stand-in org.gnome.ScreenSaver on a private session bus. The signal only makes the
    watch ask again, so a fake ActiveChanged(false) from another client cannot unlock."""
    from dbus_fast import Message, MessageType
    from dbus_fast.aio import MessageBus

    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", private_bus)
    saver_bus = await MessageBus(bus_address=private_bus).connect()
    saver = Saver()
    saver_bus.export(lock.PATH, saver)
    await saver_bus.request_name(lock.NAME)
    seen: list[bool] = []
    watch = lock.ScreenLockWatch(seen.append)
    await watch.start()
    try:
        assert watch.available and seen == [True]  # locked at boot
        liar = await MessageBus(bus_address=private_bus).connect()
        liar.send(
            Message(
                message_type=MessageType.SIGNAL,
                path=lock.PATH,
                interface=lock.IFACE,
                member="ActiveChanged",
                signature="b",
                body=[False],
            )
        )
        for _ in range(50):
            if len(seen) > 1:
                break
            await asyncio.sleep(0.02)
        assert seen[-1] is True  # asked again: still locked
        saver.active = False
        assert await watch.active() is False
        liar.disconnect()
    finally:
        await watch.stop()
        saver_bus.disconnect()
    assert await watch.active() is None
