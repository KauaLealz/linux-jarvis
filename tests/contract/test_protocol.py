"""The CLI <-> daemon protocol over a real Unix socket (plan 2481-2502)."""

from __future__ import annotations

import asyncio
import os
import socket
import stat
import threading
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from linux_jarvis import brand, errors, protocol
from linux_jarvis.paths import Paths
from linux_jarvis.policy.types import Question
from linux_jarvis.server import CommandRegistry, Reply, ReplyAskChannel, Request, SocketServer

seen: dict[str, Any] = {}


async def h_ask(req: Request, reply: Reply) -> dict[str, Any]:
    await reply.say("Certo, vou preparar o e-mail.")
    await reply.step(True, "abriu o Gmail no Firefox")
    answer = await ReplyAskChannel(reply).ask(
        Question("Enviar este e-mail?", {"Para": "ana.souza@exemplo.com"}, timeout=float(req.arg("timeout", 5)))
    )
    seen["peer"] = req.peer
    return {"sent": answer.yes, "timed_out": answer.timed_out}


async def h_slow(req: Request, reply: Reply) -> None:
    await reply.cancelled.wait()  # a well-behaved handler stops on cancel
    seen["cancel_seen"] = True


async def h_stubborn(req: Request, reply: Reply) -> None:
    await asyncio.sleep(60)  # ignores cancel: the server cancels it after the grace period


async def h_gives_up(req: Request, reply: Reply) -> None:
    await reply.cancelled.wait()
    raise asyncio.CancelledError  # ends itself as cancelled (core does this on stop)


async def h_fail(req: Request, reply: Reply) -> None:
    raise errors.JarvisError("Gmail did not open.", "Open Firefox and try again.", code="gmail")


async def h_crash(req: Request, reply: Reply) -> None:
    raise RuntimeError("bug")


@pytest.fixture
async def server(jpaths: Paths, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[SocketServer]:
    monkeypatch.setattr("linux_jarvis.server.CANCEL_GRACE", 0.2)
    reg = CommandRegistry()
    handlers = {"ask": h_ask, "slow": h_slow, "stubborn": h_stubborn, "gives_up": h_gives_up}
    for name, fn in {**handlers, "fail": h_fail, "crash": h_crash}.items():
        reg.add(name, fn)
    srv = SocketServer(jpaths.socket, reg)
    await srv.start()
    yield srv
    await srv.close()


def client_session(script: list[Any]) -> list[dict[str, Any]]:
    """Run a blocking client: send the request, react to events as scripted."""
    out: list[dict[str, Any]] = []
    with protocol.Client(timeout=10) as c:
        c.send(script[0])
        while (msg := c.read()) is not None:
            out.append(msg)
            if msg.get("ev") == "ask" and len(script) > 1:
                action = script[1]
                if action == "cancel":
                    c.send(protocol.CANCEL)
                elif action != "ignore":
                    c.send(protocol.answer(msg["id"], action))
            if msg.get("ev") == "done":
                break
    return out


async def test_round_trip_matches_the_plan_example(server: SocketServer) -> None:
    msgs = await asyncio.to_thread(client_session, [protocol.request("ask", text="manda o relatório", tty=True), "yes"])
    assert [m.get("ev") for m in msgs] == ["say", "step", "ask", "done"]
    assert msgs[0] == {"ev": "say", "text": "Certo, vou preparar o e-mail."}
    assert msgs[1] == {"ev": "step", "ok": True, "text": "abriu o Gmail no Firefox"}
    ask = msgs[2]
    assert ask["title"] == "Enviar este e-mail?" and ask["fields"] == {"Para": "ana.souza@exemplo.com"}
    assert isinstance(ask["id"], int) and ask["timeout"] == 5
    assert msgs[3] == {"ev": "done", "state": "done", "data": {"sent": True, "timed_out": False}}


async def test_unanswered_question_counts_as_no(server: SocketServer) -> None:
    req = protocol.request("ask", text="x", timeout=0.2)
    msgs = await asyncio.to_thread(client_session, [req, "ignore"])
    assert msgs[-1]["data"] == {"sent": False, "timed_out": True}


async def test_cancel_reaches_the_handler(server: SocketServer) -> None:
    seen.pop("cancel_seen", None)

    def run() -> dict[str, Any]:
        with protocol.Client(timeout=5) as c:
            c.send(protocol.request("slow"))
            c.send(protocol.CANCEL)
            msg = c.read()
            assert msg is not None
            return msg

    done = await asyncio.to_thread(run)
    assert done == {"ev": "done", "state": "cancelled"}
    assert seen["cancel_seen"]


async def test_handler_ignoring_cancel_is_cancelled_after_grace(server: SocketServer) -> None:
    def run() -> dict[str, Any] | None:
        with protocol.Client(timeout=5) as c:
            c.send(protocol.request("stubborn"))
            c.send(protocol.CANCEL)
            return c.read()

    assert await asyncio.to_thread(run) == {"ev": "done", "state": "cancelled"}


async def test_handler_raising_cancelled_still_ends_with_done(server: SocketServer) -> None:
    def run() -> dict[str, Any] | None:
        with protocol.Client(timeout=5) as c:
            c.send(protocol.request("gives_up"))
            c.send(protocol.CANCEL)
            return c.read()

    assert await asyncio.to_thread(run) == {"ev": "done", "state": "cancelled"}


async def test_errors_carry_what_and_fix(server: SocketServer) -> None:
    with pytest.raises(errors.JarvisError) as info:
        await asyncio.to_thread(protocol.call, "fail")
    assert info.value.code == "gmail" and info.value.fix == "Open Firefox and try again."
    with pytest.raises(errors.JarvisError) as crash:
        await asyncio.to_thread(protocol.call, "crash")
    assert crash.value.code == "internal" and "bug" not in crash.value.what


async def test_unknown_and_not_built_commands(server: SocketServer) -> None:
    with pytest.raises(errors.JarvisError) as unknown:
        await asyncio.to_thread(protocol.call, "dance")
    assert unknown.value.code == "unknown_command"
    with pytest.raises(errors.JarvisError) as nb:
        await asyncio.to_thread(protocol.call, "listen")
    assert nb.value.code == "not_built"


async def test_bad_first_line_is_refused(server: SocketServer, jpaths: Paths) -> None:
    def run(line: bytes) -> dict[str, Any] | None:
        with protocol.Client(timeout=5) as c:
            c.sock.sendall(line)
            return c.read()

    for line in (b"not json\n", b'{"v": 2, "cmd": "ask"}\n', b'{"v": 1}\n'):
        msg = await asyncio.to_thread(run, line)
        assert msg is not None and msg["state"] == "failed" and msg["error"]["code"] == "protocol"


async def test_socket_is_private_and_peer_is_identified(server: SocketServer, jpaths: Paths) -> None:
    assert stat.S_IMODE(jpaths.socket.stat().st_mode) == 0o600
    await asyncio.to_thread(client_session, [protocol.request("ask", text="x"), "no"])
    peer = seen["peer"]
    assert peer.pid == os.getpid() and peer.uid == os.getuid()
    assert peer.cgroup == protocol.read_cgroup("self")
    assert not peer.from_jarvis  # same process, and the test runner is not the service


async def test_stale_socket_file_is_replaced(jpaths: Paths) -> None:
    jpaths.socket.parent.mkdir(parents=True, exist_ok=True)
    with socket.socket(socket.AF_UNIX) as s:
        s.bind(str(jpaths.socket))  # bound, never listening: stale
    srv = SocketServer(jpaths.socket, CommandRegistry())
    await srv.start()
    await srv.close()
    assert not jpaths.socket.exists()


def test_classify_peer_by_cgroup() -> None:
    service = f"/user.slice/user-1000.slice/user@1000.service/app.slice/{brand.SERVICE_UNIT}"
    me = os.getpid()
    inside = protocol.classify_peer(1, 1000, 1000, own_pid=me, own_cgroup=service, cgroup=service)
    assert inside.from_jarvis and inside.reason == "service-cgroup"
    terminal = f"/user.slice/user-1000.slice/user@1000.service/app.slice/{brand.TERMINAL_UNIT_PREFIX}3.scope"
    term = protocol.classify_peer(1, 1000, 1000, own_pid=me, own_cgroup=service, cgroup=terminal)
    assert term.from_jarvis and term.reason == "terminal-unit"
    user = "/user.slice/user-1000.slice/user@1000.service/app.slice/app-gnome-ptyxis-1.scope"
    assert not protocol.classify_peer(1, 1000, 1000, own_pid=me, own_cgroup=service, cgroup=user).from_jarvis
    # Outside systemd (dev run) the shared terminal cgroup must not count as "from Jarvis".
    assert not protocol.classify_peer(1, 1000, 1000, own_pid=me, own_cgroup=user, cgroup=user).from_jarvis


def test_descendant_of_the_daemon_is_from_jarvis() -> None:
    import subprocess
    import sys

    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(5)"])
    try:
        info = protocol.classify_peer(child.pid, 0, 0, own_pid=os.getpid(), own_cgroup="", cgroup="/x")
        assert info.from_jarvis and info.reason == "descendant"
    finally:
        child.kill()
        child.wait()


def test_framing() -> None:
    raw = protocol.encode({"ev": "say", "text": "linha\ncom quebra"})
    assert raw.count(b"\n") == 1 and protocol.decode(raw)["text"] == "linha\ncom quebra"
    with pytest.raises(protocol.ProtocolError):
        protocol.decode(b"[1, 2]")
    with pytest.raises(protocol.ProtocolError):
        protocol.encode({"x": "y" * protocol.MAX_LINE})
    with pytest.raises(protocol.ProtocolError):
        protocol.request("ask", v=2)
    assert protocol.validate_request(protocol.request("mute", on=True)) == ("mute", {"on": True})


def test_threads_can_use_the_client_concurrently(jpaths: Paths) -> None:
    """Many CLI processes at once (stop while a request runs) are independent connections."""

    async def main() -> list[Any]:
        reg = CommandRegistry()

        async def ping(req: Request, reply: Reply) -> str:
            await asyncio.sleep(0.05)
            return "pong"

        reg.add("ping", ping)
        srv = SocketServer(jpaths.socket, reg)
        await srv.start()
        try:
            return await asyncio.gather(*[asyncio.to_thread(protocol.call, "ping") for _ in range(8)])
        finally:
            await srv.close()

    assert asyncio.run(main()) == ["pong"] * 8
    assert threading.active_count() >= 1


def test_client_reports_daemon_not_running(tmp_path: Path) -> None:
    with pytest.raises(errors.JarvisError) as info:
        protocol.Client(tmp_path / "none.sock")
    assert info.value.code == "daemon_not_running"
