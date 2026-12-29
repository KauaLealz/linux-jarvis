"""``jarvis "..."`` over the real socket server: say/step/done events and Ctrl+C (I2)."""

from __future__ import annotations

import asyncio
import json
import os
from typing import Any

from linux_jarvis import protocol
from linux_jarvis.server import SocketServer

from .conftest import Harness


async def _open(core: Harness) -> tuple[SocketServer, asyncio.StreamReader, asyncio.StreamWriter]:
    server = SocketServer(core.ctx.paths.socket, core.ctx.commands)
    await server.start()
    reader, writer = await asyncio.open_unix_connection(os.fspath(core.ctx.paths.socket))
    return server, reader, writer


async def _read_until_done(reader: asyncio.StreamReader) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    while True:
        line = await asyncio.wait_for(reader.readline(), 15)
        msg = json.loads(line)
        out.append(msg)
        if msg["ev"] == "done":
            return out


async def test_ask_streams_events_and_ends_with_done(core: Harness) -> None:
    server, reader, writer = await _open(core)
    try:
        writer.write(protocol.encode(protocol.request("ask", text='TOOL recall {"query": "designer"}', tty=False)))
        await writer.drain()
        msgs = await _read_until_done(reader)
    finally:
        writer.close()
        await server.close()
    kinds = [m["ev"] for m in msgs]
    assert kinds[-1] == "done" and msgs[-1]["state"] == "done"
    assert {"ev": "step", "ok": True, "text": "recall designer"} in msgs
    assert {"ev": "say", "text": "Checking memory."} in msgs
    assert any(m["ev"] == "say" and "Ana is a designer" in m.get("show", "") for m in msgs)
    assert kinds.index("step") < kinds.index("done")
    assert msgs[-1]["data"]["timings"]["first_say"] is not None


async def test_ctrl_c_cancels_only_that_request(core: Harness) -> None:
    server, reader, writer = await _open(core)
    try:
        writer.write(protocol.encode(protocol.request("ask", text="SLOW", tty=True)))
        await writer.drain()
        while True:
            msg = json.loads(await asyncio.wait_for(reader.readline(), 15))
            if msg["ev"] == "say":
                break
        loop = asyncio.get_running_loop()
        t0 = loop.time()
        writer.write(protocol.encode(protocol.CANCEL))
        await writer.drain()
        msgs = await _read_until_done(reader)
        took = loop.time() - t0
    finally:
        writer.close()
        await server.close()
    assert msgs[-1]["state"] == "cancelled" and took < 1.0
    rows = core.runner.store.recent(since=0, limit=5)
    assert rows and core.received("cancel")
    # The daemon keeps serving: the next request works.
    assert (await core.runner.run("after", core.runner.current or _cli())).state == "done"


def _cli() -> Any:
    from linux_jarvis.policy.types import Origin, RequestContext

    return RequestContext(origin=Origin.CLI)


async def test_empty_request_fails_with_a_fix(core: Harness) -> None:
    server, reader, writer = await _open(core)
    try:
        writer.write(protocol.encode(protocol.request("ask", text="   ")))
        await writer.drain()
        msgs = await _read_until_done(reader)
    finally:
        writer.close()
        await server.close()
    assert msgs[-1]["state"] == "failed" and msgs[-1]["error"]["code"] == "empty" and msgs[-1]["error"]["fix"]
