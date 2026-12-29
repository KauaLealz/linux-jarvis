"""I7 (K31): text by pipe and JSON output, against a real socket server and the real CLI.

The gaps written down in docs/dev/requests/schedule.md (I7-1 to I7-4) are closed;
their tests below pass. The CLI runs in a new session, so it has no terminal to ask in.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from collections.abc import AsyncIterator
from typing import Any

import pytest

from linux_jarvis import errors
from linux_jarvis.paths import Paths
from linux_jarvis.server import CommandRegistry, Reply, Request, SocketServer

seen: list[dict[str, Any]] = []


async def ask(req: Request, reply: Reply) -> dict[str, Any]:
    seen.append(dict(req.args))
    text = str(req.arg("text", ""))
    if text == "fail":
        raise errors.JarvisError("it broke", "fix it", code="broke")
    if text == "ask me":
        answer = await reply.ask("Send it?", {"To": "ana"}, timeout=2)
        return {"message": answer.value}
    if text == "show me":
        await reply.say("", show="| a | b |")
        return {"message": "ok"}
    await reply.step(True, "looked")
    await reply.say(f"you said: {text}")
    return {"message": "ok"}


@pytest.fixture
async def server(jpaths: Paths) -> AsyncIterator[Paths]:
    seen.clear()
    reg = CommandRegistry()
    reg.add("ask", ask)
    srv = SocketServer(jpaths.socket, reg)
    await srv.start()
    yield jpaths
    await srv.close()


async def jarvis(*args: str, stdin: bytes | None = None) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "linux_jarvis.cli",
        *args,
        stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env={**os.environ, "LANG": "C.UTF-8"},
        start_new_session=True,  # no controlling terminal: questions are never asked on yours
    )
    out, err = await asyncio.wait_for(proc.communicate(stdin), 20)
    return proc.returncode or 0, out.decode(), err.decode()


async def test_piped_text_is_the_request_and_json_is_one_event_per_line(server: Paths) -> None:
    code, out, _ = await jarvis("--json", stdin=b"open the project\n")
    events = [json.loads(line) for line in out.splitlines()]
    assert code == 0
    assert [e["ev"] for e in events] == ["step", "say", "done"]
    assert events[-1] == {"ev": "done", "state": "done", "data": {"message": "ok"}}
    assert seen[0]["text"] == "open the project" and not seen[0].get("stdin")


async def test_piped_output_is_context_for_the_request(server: Paths) -> None:
    code, out, _ = await jarvis("why did it fail?", "--json", stdin=b"3 tests failed\n")
    assert code == 0 and json.loads(out.splitlines()[-1])["state"] == "done"
    assert seen[0]["text"] == "why did it fail?" and seen[0]["stdin"] == "3 tests failed\n"


async def test_failed_request_in_json_exits_1_with_the_error(server: Paths) -> None:
    code, out, _ = await jarvis("fail", "--json")
    last = json.loads(out.splitlines()[-1])
    assert code == 1
    assert last["state"] == "failed" and last["error"] == {"code": "broke", "what": "it broke", "fix": "fix it"}


async def test_plain_mode_prints_say_and_steps(server: Paths) -> None:
    code, out, _ = await jarvis("hello")
    assert code == 0 and out.splitlines() == ["✓ looked", "you said: hello", "ok"]


async def test_json_flag_before_a_command(server: Paths) -> None:
    # I7-1. The test server has no status handler: the command runs and fails (1), it is
    # not rejected by the argument parser (2).
    code, _, err = await jarvis("--json", "status")
    assert code == 1 and "No such option" not in err


async def test_not_running_in_json_mode_prints_a_json_error(jpaths: Paths) -> None:
    # I7-2
    code, out, _ = await jarvis("--json", "hello")
    assert code == 3
    assert json.loads(out.splitlines()[-1])["error"]["code"] == "daemon_not_running"


async def test_json_mode_shows_the_question_and_the_answer(server: Paths) -> None:
    # I7-3: no terminal, so the CLI answers "no" and says so.
    code, out, _ = await jarvis("ask me", "--json")
    events = [json.loads(line) for line in out.splitlines()]
    assert code == 0
    assert [e["ev"] for e in events] == ["ask", "answer", "done"]
    assert events[0]["title"] == "Send it?" and events[1] == {"ev": "answer", "id": events[0]["id"], "value": "no"}
    assert events[-1]["data"] == {"message": "no"}


async def test_an_empty_pipe_in_json_mode_is_a_json_error(server: Paths) -> None:
    # I7-4
    code, out, _ = await jarvis("--json", stdin=b"")
    assert code == 1
    assert json.loads(out.splitlines()[-1])["error"]["code"] == "bad_argument"
    assert seen == []


async def test_a_show_block_prints_no_empty_line(server: Paths) -> None:
    code, out, _ = await jarvis("show me")
    assert code == 0 and out.splitlines() == ["| a | b |", "ok"]
