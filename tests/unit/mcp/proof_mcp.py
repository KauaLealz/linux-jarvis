"""Manual proof for integrations/mcp (not collected by pytest). Run with a scratch JARVIS_HOME.

    uv run python -m tests.unit.mcp.proof_mcp ask <action> [name]   # like the terminal: answers asks "yes"
    uv run python -m tests.unit.mcp.proof_mcp rule "<text>"          # socket "rules add", answers "yes"
    uv run python -m tests.unit.mcp.proof_mcp context7               # real Context7: list + one read call
    uv run python -m tests.unit.mcp.proof_mcp plane                  # fake Plane: list passes, delete asked/refused

Never point it at servers that change things: Context7 is read-only and needs no token.
"""

from __future__ import annotations

import asyncio
import sys
import tempfile
from pathlib import Path

from linux_jarvis import paths, protocol
from linux_jarvis.core.events import CancelToken
from linux_jarvis.integrations.mcp import config, manage
from linux_jarvis.integrations.mcp.backend import McpManager
from linux_jarvis.policy.types import Category, Origin, RequestContext, StubPolicy
from tests.unit.mcp.helpers import AskingPolicy, Scripted, fake_entry


def ask_like_terminal(cmd: str, **args: object) -> None:
    """What ``jarvis mcp import Context7`` will do once the CLI answers questions (request file)."""
    with protocol.Client(timeout=60) as client:
        client.send(protocol.request(cmd, tty=True, **args))
        while True:
            msg = client.read()
            if msg is None:
                return
            if msg.get("ev") == protocol.EV_ASK:
                print(f"? {msg['title']}  -> yes")
                client.send(protocol.answer(msg["id"], "yes"))
            elif msg.get("ev") == protocol.EV_STEP:
                print(f"  {'✓' if msg.get('ok') else '✗'} {msg.get('text')}")
            elif msg.get("ev") == protocol.EV_DONE:
                data = msg.get("data") or {}
                print(msg.get("state"), (data.get("message") if isinstance(data, dict) else "") or msg.get("error"))
                return


def ctx(*answers: str) -> RequestContext:
    return RequestContext(origin=Origin.CLI, ask=Scripted(*answers), cancel=CancelToken())


async def context7() -> None:
    p = paths.resolve().ensure()
    mgr = McpManager(p, policy=lambda: policy)
    policy = StubPolicy(allow={Category.READ})
    try:
        tools = await mgr.list_tools("Context7")
        print("servers:", [(s.name, s.up, s.tools) for s in mgr.servers()])
        print("tools:", [t.name for t in tools])
        req = ctx()
        result = await mgr.call_tool(
            "Context7", "resolve-library-id", {"libraryName": "httpx", "query": "async HTTP client in Python"}, req
        )
        action = policy.calls[-1]
        print("action:", action.category.value, "|", action.summary)
        print("ok:", result.ok, "| external_text:", req.external_text)
        print("text:", (result.text or result.reason)[:400].replace("\n", " / "))
    finally:
        await mgr.close()


async def plane() -> None:
    with tempfile.TemporaryDirectory(prefix="mcp-proof-", dir="/tmp") as tmp:
        p = paths.Paths(Path(tmp) / "config", Path(tmp) / "data", Path(tmp) / "state", Path(tmp) / "run").ensure()
        config.save_servers(p.mcp_file, {"plane": fake_entry()})
        stub = StubPolicy(allow={Category.READ})
        mgr = McpManager(p, policy=lambda: current)
        current: StubPolicy | AskingPolicy = stub
        try:
            note = await manage.approve(mgr, "plane", ask=Scripted("yes"))
            print("import:", note)
            listed = await mgr.call_tool("plane", "work_items", {"action": "list"}, ctx())
            print(f"list   -> {stub.calls[-1].category.value:12} ok={listed.ok} {listed.text!r}")
            refused = await mgr.call_tool("plane", "work_items", {"action": "delete", "id": "JAR-1"}, ctx())
            print(f"delete -> {stub.calls[-1].category.value:12} ok={refused.ok} reason={refused.reason!r}")
            new = await mgr.call_tool("plane", "work_items", {"action": "archive_all"}, ctx())
            print(f"new action -> {stub.calls[-1].category.value:8} ok={new.ok}")
            current = asking = AskingPolicy()
            req = ctx("no")
            said_no = await mgr.call_tool("plane", "work_items", {"action": "delete", "id": "JAR-1"}, req)
            q = req.ask.questions[0]  # type: ignore[attr-defined]
            print(f"asked: {q.title!r} fields={dict(q.fields)} -> no; ok={said_no.ok} {said_no.reason!r}")
            after = await mgr.call_tool("plane", "work_items", {"action": "list"}, ctx())
            print("still there:", after.text.splitlines(), "| records:", [r[1].decision.value for r in asking.records])
        finally:
            await mgr.close()


if __name__ == "__main__":
    mode = sys.argv[1]
    if mode == "ask":
        ask_like_terminal("mcp", action=sys.argv[2], name=sys.argv[3] if len(sys.argv) > 3 else None)
    elif mode == "rule":
        ask_like_terminal("rules", action="add", text=sys.argv[2])
    elif mode == "context7":
        asyncio.run(context7())
    else:
        asyncio.run(plane())
