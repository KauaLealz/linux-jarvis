"""The fake ACP adapter of tests/unit/core, replaying a whole task script per request.

Run as ``python fake_agent.py <log> <script.json>``. ``script.json`` maps a request text (the
text after the last ``---`` line of the prompt, stripped) to its runs: the first time the
request comes the first list of steps plays, the second time the second one (the last list
repeats). A step is one of:

* ``{"tool": "<name>", "args": {...}}``: call a Jarvis tool through MCP-over-ACP, like the
  ``TOOL`` script of fake_adapter.py (one more trip to "Claude" per call);
* ``{"say": "<text>"}``: stream text as the answer;
* ``{"wait_cancel": true}``: stream a dot every 0.1 s until the turn is cancelled.

The string ``$id`` in tool arguments becomes the last memory id a tool answered
("saved f-69c9ee"), so a script can forget what it just remembered.

A request with no script is answered by fake_adapter.py itself (its own scripts or the echo).
No Claude quota is used.
"""

from __future__ import annotations

import asyncio
import json
import re
import sys
import uuid
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # the repo root, for "tests"

from acp.schema import PromptResponse, ToolCallProgress, ToolCallStart

from tests.unit.core.fake_adapter import FakeAgent, record, run_agent

SCRIPT = Path(sys.argv[2]) if len(sys.argv) > 2 else None
MEMORY_ID = re.compile(r"\b[a-z]-[0-9a-f]{6}\b")


def runs_for(request: str) -> list[list[dict[str, Any]]] | None:
    if SCRIPT is None:
        return None
    try:
        scripts = json.loads(SCRIPT.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return scripts.get(request.strip())


class TaskAgent(FakeAgent):
    def __init__(self) -> None:
        super().__init__()
        self.seen: dict[str, int] = {}
        self.last_id = ""

    async def _script(self, sid: str, request: str, full: str, cancel: asyncio.Event) -> PromptResponse:
        runs = runs_for(request)
        if not runs:
            return await super()._script(sid, request, full, cancel)
        n = self.seen[request] = self.seen.get(request, -1) + 1
        for step in runs[min(n, len(runs) - 1)]:
            if "tool" in step:
                args = json.loads(json.dumps(step.get("args") or {}).replace("$id", self.last_id))
                text = await self._tool(sid, step["tool"], args)
                if found := MEMORY_ID.findall(text):
                    self.last_id = found[-1]
                record("task_tool", name=step["tool"], args=args, result=text[:500])
            elif "say" in step:
                await self._say(sid, step["say"])
            elif step.get("wait_cancel"):
                while not cancel.is_set():
                    await self._say(sid, ". ")
                    await asyncio.sleep(0.1)
                return PromptResponse(stop_reason="cancelled")
        return PromptResponse(stop_reason="end_turn")

    async def _tool(self, sid: str, name: str, args: dict[str, Any]) -> str:
        tid = uuid.uuid4().hex[:8]
        await self.conn.session_update(
            session_id=sid,
            update=ToolCallStart(
                session_update="tool_call", tool_call_id=tid, title=f"jarvis: {name}", status="pending"
            ),
        )
        res = await self.conn.mcp_message(
            server_id=self.sessions[sid]["servers"].get("jarvis"),
            request_id=uuid.uuid4().hex,
            method="tools/call",
            params={"name": name, "arguments": args},
            session_id=sid,
            tool_call_id=tid,
        )
        await self.conn.session_update(
            session_id=sid,
            update=ToolCallProgress(session_update="tool_call_update", tool_call_id=tid, status="completed"),
        )
        return "".join(c.get("text", "") for c in res.result.get("content", []))


async def main() -> None:
    await run_agent(TaskAgent(), use_unstable_protocol=True)  # type: ignore[arg-type]


if __name__ == "__main__":
    record("start", argv=sys.argv)
    asyncio.run(main())
