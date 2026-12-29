from __future__ import annotations

import asyncio
import os
import socket
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from linux_jarvis import daemon, protocol
from linux_jarvis.core.events import DaemonReady
from linux_jarvis.paths import Paths
from linux_jarvis.policy.types import NoAskChannel, Origin, RequestContext
from linux_jarvis.subsystem import SubsystemState
from tests.fake_subsystems.good import Good

FAKES = (
    ("good", "tests.fake_subsystems.good"),
    ("broken", "tests.fake_subsystems.broken"),
    ("bad_import", "tests.fake_subsystems.bad_import"),
    ("missing", "tests.fake_subsystems.not_written_yet"),
)


@pytest.fixture
async def running(jpaths: Paths, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[daemon.Daemon]:
    monkeypatch.setattr(daemon, "SUBSYSTEMS", FAKES)
    d = daemon.Daemon(jpaths)
    task = asyncio.ensure_future(d.run())
    for _ in range(200):
        settled = d.ctx.subsystems and all(r.state != SubsystemState.STARTING for r in d.ctx.subsystems.values())
        if settled and jpaths.socket.exists():
            break
        await asyncio.sleep(0.01)
    yield d
    d.request_shutdown("test")
    assert await asyncio.wait_for(task, 5) == 0


async def call(cmd: str, **args: Any) -> Any:
    return await asyncio.to_thread(protocol.call, cmd, **args)


async def test_plan_b_failures_are_reported_and_the_daemon_keeps_running(running: daemon.Daemon) -> None:
    states = {n: r.state for n, r in running.ctx.subsystems.items()}
    assert states == {
        "good": SubsystemState.RUNNING,
        "broken": SubsystemState.FAILED,
        "bad_import": SubsystemState.FAILED,
        "missing": SubsystemState.NOT_BUILT,
    }
    assert "no microphone library" in running.ctx.subsystems["broken"].error
    assert await call("echo", text="hi") == {"echo": "hi"}


async def test_status_aggregates_rows_and_counters(running: daemon.Daemon) -> None:
    data = await call("status")
    assert isinstance(data, dict)
    assert data["rows"]["mode"] == {"text": "Balanced", "level": "ok"}
    assert data["rows"]["microphone"]["level"] == "warn"
    assert data["today"] == {"requests": 18, "refused": 1}
    assert data["subsystems"]["broken"]["state"] == "failed"
    assert data["pid"] == os.getpid()


async def test_doctor_collects_checks_and_fixes(running: daemon.Daemon) -> None:
    data = await call("doctor")
    assert isinstance(data, dict)
    names = [c["name"] for c in data["checks"]]
    assert "Good thing" in names and "Fixable thing" in names and "broken" in names
    assert data["not_built"] == ["missing"]
    fixed = await call("doctor", fix="good:Fixable thing")
    assert isinstance(fixed, dict) and fixed["checks"][0]["ok"]


async def test_stop_and_mute_post_events(running: daemon.Daemon) -> None:
    seen: list[str] = []
    running.ctx.bus.subscribe(None, lambda e: seen.append(type(e).__name__))
    assert await call("stop") == {"stopped": True}
    assert await call("mute", on=False) == {"muted": False}
    await running.ctx.bus.drain()
    assert "StopRequested" in seen and "MuteRequested" in seen


async def test_quit_stops_subsystems_and_removes_the_socket(jpaths: Paths, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(daemon, "SUBSYSTEMS", FAKES[:1])
    Good.stopped = False
    d = daemon.Daemon(jpaths)
    task = asyncio.ensure_future(d.run())
    for _ in range(200):
        if jpaths.socket.exists():
            break
        await asyncio.sleep(0.01)
    assert await call("quit") == {"quitting": True}
    assert await asyncio.wait_for(task, 5) == 0
    assert Good.stopped and not jpaths.socket.exists()


async def test_second_daemon_refuses_to_start(running: daemon.Daemon, jpaths: Paths) -> None:
    other = daemon.Daemon(jpaths)
    assert await other.run() == 1


async def test_subsystem_selection_env(jpaths: Paths, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(daemon, "SUBSYSTEMS", FAKES)
    monkeypatch.setenv("JARVIS_SUBSYSTEMS", "good")
    assert [n for n, _ in daemon.Daemon(jpaths)._selected()] == ["good"]
    monkeypatch.setenv("JARVIS_SUBSYSTEMS", "none")
    assert daemon.Daemon(jpaths)._selected() == ()


def test_sd_notify_sends_a_datagram(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "notify"
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
        sock.bind(str(path))
        monkeypatch.setenv("NOTIFY_SOCKET", str(path))
        assert daemon.sd_notify("READY=1")
        assert sock.recv(100) == b"READY=1"
    monkeypatch.delenv("NOTIFY_SOCKET")
    assert not daemon.sd_notify("READY=1")


def test_watchdog_interval(monkeypatch: pytest.MonkeyPatch) -> None:
    assert daemon.watchdog_interval() is None
    monkeypatch.setenv("WATCHDOG_USEC", "60000000")
    assert daemon.watchdog_interval() == 30
    monkeypatch.setenv("WATCHDOG_PID", "1")
    assert daemon.watchdog_interval() is None


def test_broken_config_falls_back_to_defaults(jpaths: Paths) -> None:
    jpaths.config_file.write_text("language = \n")
    d = daemon.Daemon(jpaths)
    assert d.config_problem and d.ctx.config.get("watch.interval") == "1m"


def test_the_service_list_covers_every_module() -> None:
    names = [n for n, _ in daemon.SUBSYSTEMS]
    assert names[0] == "policy" and len(set(names)) == len(names)
    for _name, module in daemon.SUBSYSTEMS:
        assert module.endswith(".service")


async def test_daemon_ready_comes_after_every_subsystem(jpaths: Paths, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(daemon, "SUBSYSTEMS", FAKES)
    d = daemon.Daemon(jpaths)
    states: list[set[SubsystemState]] = []
    d.ctx.bus.subscribe(DaemonReady, lambda e: states.append({r.state for r in d.ctx.subsystems.values()}))
    task = asyncio.ensure_future(d.run())
    for _ in range(200):
        if states:
            break
        await asyncio.sleep(0.01)
    d.request_shutdown("test")
    assert await asyncio.wait_for(task, 5) == 0
    assert len(states) == 1 and SubsystemState.STARTING not in states[0]


async def test_ask_channel_per_origin(running: daemon.Daemon) -> None:
    class Notification(NoAskChannel):
        pass

    voice = RequestContext(origin=Origin.VOICE)
    assert type(running.ctx.ask_channel(voice)) is NoAskChannel  # nobody installed one: every question is a no
    running.ctx.set_ask_channel(Origin.VOICE, lambda req: Notification())
    assert isinstance(running.ctx.ask_channel(voice), Notification)
    assert type(running.ctx.ask_channel(RequestContext(origin=Origin.SCHEDULE))) is NoAskChannel
