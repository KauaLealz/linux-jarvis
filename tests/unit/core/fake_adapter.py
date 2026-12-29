"""A fake claude-agent-acp: a real ACP agent over stdio, scripted by the request text.

Run as ``python fake_adapter.py``. Core spawns it exactly like the real adapter (set
``JARVIS_ACP_ADAPTER="<python> <this file>"``), so the whole ACP path is exercised: initialize,
auth_status, session/new with MCP-over-ACP discovery, config options, prompt streaming,
tool calls through ``mcp/message``, cancel, close and quota updates. No Claude quota is used.

Scripts (the request is the text after the last ``---`` line of the prompt):

* ``TOOL <name> <json args>``: call a Jarvis tool through MCP-over-ACP, then answer;
* ``SLOW``: stream numbers every 0.1 s until cancelled;
* ``SILENT`` / ``SILENT_ONCE``: no update at all (once: only the first time);
* ``DIE`` / ``DIE_ONCE``: the process exits mid-turn (once: only the first time);
* ``QUOTA``: fail with JSON-RPC -32003; ``WEB``: a WebFetch tool call;
* ``TOOL_QUIET <name> <json args>``: call a Jarvis tool with no session update at all, then
  go silent (a tool that ran before its update arrived);
* ``CONTEXT``: echo the whole prompt inside <show>;
* anything else: "You said: <request>. That is all!" in small chunks.

Arguments: ``fake_adapter.py <log>``: JSON lines of what it received go to ``<log>`` (the
adapter gets a minimal environment, so settings come from files). ``<log>.cfg.json``, read at
each call, may set ``auth`` ("unauthenticated"), ``quota`` (percent, default 18.7) and
``delay`` (seconds before the first chunk, default 0.05).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import sys
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from acp import PROTOCOL_VERSION, RequestError, run_agent
from acp.schema import (
    AgentCapabilities,
    AgentMessageChunk,
    AuthAccount,
    AuthStatusResponse,
    CloseSessionResponse,
    Implementation,
    InitializeResponse,
    McpCapabilities,
    NewSessionResponse,
    PromptResponse,
    QuotaMeter,
    QuotaPool,
    QuotaStatusResponse,
    SessionConfigOptionSelect,
    SessionConfigSelectOption,
    SetSessionConfigOptionResponse,
    TextContentBlock,
    ToolCallProgress,
    ToolCallStart,
)

LOG = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("FAKE_ACP_LOG")


def cfg(key: str, default: Any) -> Any:
    try:
        return json.loads(Path(f"{LOG}.cfg.json").read_text()).get(key, default)
    except (OSError, ValueError, TypeError):
        return default


def record(kind: str, **data: Any) -> None:
    if LOG:
        with open(LOG, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"kind": kind, "pid": os.getpid(), **data}, default=str) + "\n")


def once(name: str) -> bool:
    """True the first time ``name`` is seen across process restarts."""
    marker = Path(LOG or "/tmp/fake-acp").with_suffix(f".{name}")
    if marker.exists():
        return False
    marker.write_text("1")
    return True


def model_option(value: str) -> SessionConfigOptionSelect:
    return SessionConfigOptionSelect(
        id="model",
        name="Model",
        current_value=value,
        type="select",
        options=[SessionConfigSelectOption(value=v, name=v) for v in ("default", "opus", "sonnet", "haiku")],
    )


class FakeAgent:
    def __init__(self) -> None:
        self.conn: Any = None
        self.sessions: dict[str, dict[str, Any]] = {}
        self.cancelled: dict[str, asyncio.Event] = {}

    def on_connect(self, conn: Any) -> None:
        self.conn = conn

    async def initialize(self, protocol_version: int, **kw: Any) -> InitializeResponse:
        record("initialize")
        return InitializeResponse(
            protocol_version=PROTOCOL_VERSION,
            agent_capabilities=AgentCapabilities(mcp_capabilities=McpCapabilities(acp=True)),
            agent_info=Implementation(name="fake-claude-agent-acp", version="0.0.1"),
        )

    async def auth_status(self, **kw: Any) -> AuthStatusResponse:
        if cfg("auth", "") == "unauthenticated":
            return AuthStatusResponse(state="unauthenticated", accounts=[])
        acc = AuthAccount(label="Claude Team", field_meta={"claudeCode": {"kind": "account"}})
        return AuthStatusResponse(state="authenticated", accounts=[acc])

    def _pools(self) -> list[QuotaPool]:
        pct = float(cfg("quota", 18.7))
        resets = datetime.now(UTC) + timedelta(hours=2)
        meters = [
            QuotaMeter(meter_id="five_hour", used_percent=pct, resets_at=resets),
            QuotaMeter(meter_id="seven_day", used_percent=pct / 2, resets_at=resets + timedelta(days=3)),
        ]
        return [QuotaPool(pool_id="plan", meters=meters, state="available")]

    async def quota_status(self, **kw: Any) -> QuotaStatusResponse:
        return QuotaStatusResponse(pools=self._pools())

    async def new_session(self, cwd: str, mcp_servers: list[Any] | None = None, **kw: Any) -> NewSessionResponse:
        sid = uuid.uuid4().hex
        servers = {}
        tools: dict[str, list[str]] = {}
        for srv in mcp_servers or []:
            servers[srv.name] = srv.server_id
            await self.conn.mcp_message(server_id=srv.server_id, request_id=uuid.uuid4().hex, method="server/discover")
            listed = await self.conn.mcp_message(
                server_id=srv.server_id, request_id=uuid.uuid4().hex, method="tools/list"
            )
            result = listed.result if hasattr(listed, "result") else {}
            tools[srv.name] = [
                t["name"] + ("*" if (t.get("_meta") or {}).get("anthropic/alwaysLoad") else "")
                for t in result.get("tools", [])
            ]
        config = {c.config_id: c.value for c in kw.get("config_options") or []}
        meta = kw.get("field_meta") or {}
        record(
            "new_session",
            session=sid,
            cwd=cwd,
            servers=servers,
            tools=tools,
            config=config,
            options=(kw.get("claudeCode") or meta.get("claudeCode") or {}).get("options"),
            system=(sp.content[0].text[:80] if (sp := kw.get("system_prompt")) is not None else None),
        )
        self.sessions[sid] = {"servers": servers, "model": config.get("model", "default")}
        return NewSessionResponse(session_id=sid, config_options=[model_option(config.get("model", "default"))])

    async def set_config_option(self, config_id: str, session_id: str, value: Any, **kw: Any) -> Any:
        record("set_config_option", config_id=config_id, value=value)
        self.sessions[session_id][config_id] = value
        return SetSessionConfigOptionResponse(config_options=[model_option(str(value))])

    async def cancel(self, session_id: str, **kw: Any) -> None:
        record("cancel", session=session_id)
        ev = self.cancelled.get(session_id)
        if ev is not None:
            ev.set()

    async def close_session(self, session_id: str, **kw: Any) -> CloseSessionResponse:
        record("close_session", session=session_id)
        self.sessions.pop(session_id, None)
        return CloseSessionResponse()

    async def _say(self, sid: str, text: str, step: int = 6) -> None:
        for i in range(0, len(text), step):
            await self.conn.session_update(
                session_id=sid,
                update=AgentMessageChunk(
                    session_update="agent_message_chunk", content=TextContentBlock(type="text", text=text[i : i + step])
                ),
            )
            await asyncio.sleep(0.005)

    async def prompt(self, session_id: str, prompt: list[Any], **kw: Any) -> PromptResponse:
        full = "".join(getattr(b, "text", "") for b in prompt)
        request = full.rsplit("\n---\n", 1)[-1].strip()
        model = self.sessions.get(session_id, {}).get("model")
        record("prompt", session=session_id, request=request, model=model, prompt=full)
        cancel = self.cancelled[session_id] = asyncio.Event()
        await asyncio.sleep(float(cfg("delay", 0.05)))
        try:
            return await self._script(session_id, request, full, cancel)
        finally:
            await self.conn.quota_status_update(pools=self._pools())

    async def _script(self, sid: str, request: str, full: str, cancel: asyncio.Event) -> PromptResponse:
        word = request.split(" ", 1)[0]
        if word == "DIE" or (word == "DIE_ONCE" and once("die")):
            os._exit(3)
        if word == "SILENT" or (word == "SILENT_ONCE" and once("silent")):
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(cancel.wait(), 60)
            return PromptResponse(stop_reason="cancelled")
        if word == "QUOTA":
            raise RequestError.quota_exceeded({"message": "rate limited"})
        if word == "SLOW":
            await self._say(sid, "Counting now. ")
            for n in range(1, 200):
                if cancel.is_set():
                    return PromptResponse(stop_reason="cancelled")
                await self._say(sid, f"{n}. ")
                await asyncio.sleep(0.1)
            return PromptResponse(stop_reason="end_turn")
        if word == "TOOL":
            _, name, args = [*request.split(" ", 2), "{}"][:3]
            server = self.sessions[sid]["servers"].get("jarvis")
            tid = uuid.uuid4().hex[:8]
            await self.conn.session_update(
                session_id=sid,
                update=ToolCallStart(
                    session_update="tool_call", tool_call_id=tid, title=f"jarvis: {name}", status="pending"
                ),
            )
            res = await self.conn.mcp_message(
                server_id=server,
                request_id=uuid.uuid4().hex,
                method="tools/call",
                params={"name": name, "arguments": json.loads(args)},
                session_id=sid,
                tool_call_id=tid,
            )
            text = "".join(c.get("text", "") for c in res.result.get("content", []))
            await self.conn.session_update(
                session_id=sid,
                update=ToolCallProgress(session_update="tool_call_update", tool_call_id=tid, status="completed"),
            )
            await self._say(sid, f"Checking memory. <show>{text}</show> Found it.")
            return PromptResponse(stop_reason="end_turn")
        if word == "TOOL_QUIET":
            _, name, args = [*request.split(" ", 2), "{}"][:3]
            await self.conn.mcp_message(
                server_id=self.sessions[sid]["servers"].get("jarvis"),
                request_id=uuid.uuid4().hex,
                method="tools/call",
                params={"name": name, "arguments": json.loads(args)},
                session_id=sid,
            )
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(cancel.wait(), 60)
            return PromptResponse(stop_reason="cancelled")
        if word == "WEB":
            tid = uuid.uuid4().hex[:8]
            await self.conn.session_update(
                session_id=sid,
                update=ToolCallStart(
                    session_update="tool_call", tool_call_id=tid, title="WebFetch https://example.com", kind="fetch"
                ),
            )
            await self.conn.session_update(
                session_id=sid,
                update=ToolCallProgress(session_update="tool_call_update", tool_call_id=tid, status="completed"),
            )
            await self._say(sid, "The page says hello.")
            return PromptResponse(stop_reason="end_turn")
        if word == "CONTEXT":
            await self._say(sid, f"Here it is. <show>{full}</show>", step=4000)
            return PromptResponse(stop_reason="end_turn")
        await self._say(sid, f"You said: {request}. That is all!")
        return PromptResponse(stop_reason="end_turn")


async def main() -> None:
    await run_agent(FakeAgent(), use_unstable_protocol=True)  # type: ignore[arg-type]


if __name__ == "__main__":
    record("start", argv=sys.argv)
    asyncio.run(main())
