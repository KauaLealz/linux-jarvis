"""MCP-over-ACP: the adapter sends every MCP request of a session to us as ``mcp/message``.

Two kinds of server are declared in ``session/new`` (docs/dev/libraries-claude.md, item 3):

* ``jarvis``: the 11 tools from ``tools.build_server()``, each marked
  ``_meta["anthropic/alwaysLoad"]`` so Claude sees them without a ToolSearch round. The
  review session gets only the memory tools;
* one per user MCP server (``ctx.backends.mcp.servers()``), named after it and left deferred
  behind ToolSearch (plan 2444-2445). Their ``tools/call`` goes to
  ``ctx.backends.mcp.call_tool``, which classifies, asks policy and retries (contract in
  integrations/mcp/api.py).

Each Jarvis tool call is posted as ``memory.events.ToolCalled`` (memory turns the calls of
a turn that worked into a recipe, plan 912). Every Jarvis tool result passes the secret
filter (``backends.secrets.redact``) here, once, so a new tool cannot forget it. The
user's servers are filtered in integrations/mcp.

Each session gets its own server ids, so a call is always tied to the session (and the
request) it came from. Each call runs under the turn's list token
(``tools.runtime.approving``), once a voice pause lets it go. Owner: core (K03).
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from acp import McpError, McpErrorResponse, McpResultResponse

from linux_jarvis import brand, errors, tools
from linux_jarvis.memory.events import ToolCalled
from linux_jarvis.policy.types import RequestContext
from linux_jarvis.tools import runtime
from linux_jarvis.tools.result import ToolResult

if TYPE_CHECKING:
    from mcp.server.mcpserver import MCPServer

    from linux_jarvis.integrations.mcp.api import McpBackend

log = logging.getLogger(__name__)

MCP_VERSION = "2026-07-28"
JARVIS_SERVER = brand.SLUG  # Claude names the tools mcp__jarvis__<tool>
MEMORY_TOOLS = frozenset({"remember", "recall", "forget"})
#: Tools whose ok result carries text someone else may have written (page, mail, terminal,
#: file, transcript): the request's ``external_text`` mark goes on (plan 1894-1896).
EXTERNAL_TOOLS = frozenset({"look", "open", "act", "listen", "terminal", "run"})
_REFUSED_MARK = runtime.NEXT_REFUSED


@dataclass
class ToolStats:
    """What the tools did during one prompt (reset at each prompt)."""

    in_flight: int = 0
    calls: int = 0
    failures: int = 0  # ok: false, not counting refusals by policy


@dataclass
class Route:
    server: str  # name Claude sees ("jarvis", "plane")
    session_id: str
    request: Callable[[], RequestContext | None]
    allowed: frozenset[str] | None = None  # jarvis server: tool names offered; None = all
    user: bool = False
    stats: ToolStats = field(default_factory=ToolStats)


def _error(code: int, message: str) -> McpErrorResponse:
    return McpErrorResponse(error=McpError(code=code, message=message))


def _text_result(text: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}]}


def _result_text(result: dict[str, Any]) -> str:
    parts = [c.get("text", "") for c in result.get("content") or [] if isinstance(c, dict) and c.get("type") == "text"]
    return "\n".join(parts)


def _redacted(result: dict[str, Any]) -> dict[str, Any]:
    """``result`` with each text item through the secret filter (plan 2593-2596).

    Without a running filter the text passes as is: the tools whose output may hold
    secrets (``run``, ``terminal``) withhold it themselves then, and failing closed here
    would stop every tool while the vault subsystem is off."""
    items = [
        c
        for c in result.get("content") or []
        if isinstance(c, dict) and c.get("type") == "text" and isinstance(c.get("text"), str)
    ]
    try:
        redact = runtime.host().backends.secrets.redact
        clean = [redact(c["text"]) for c in items]
    except errors.JarvisError:
        return result
    for c, text in zip(items, clean, strict=True):
        c["text"] = text
    return result


async def _always(_req: RequestContext) -> bool:
    return True


def build_tools_server() -> MCPServer:
    """``tools.build_server()``; if one tool module fails to import, the others still work
    (plan B: one broken tool must not take the 11 down). The failure is logged."""
    try:
        return tools.build_server()
    except Exception:
        log.exception("building the tool server failed; retrying tool by tool")
    from mcp.server.mcpserver import MCPServer

    server: MCPServer = MCPServer(tools.SERVER_NAME, log_level=None, warn_on_duplicate_tools=True)
    for name in tools.TOOL_NAMES:
        try:
            server.add_tool(tools.tool_function(name), name=name, structured_output=False)
        except Exception:
            log.exception("tool %s is unavailable", name)
    return server


class McpBridge:
    def __init__(
        self,
        mcp_backend: Callable[[], McpBackend],
        server_factory: Callable[[], MCPServer] = build_tools_server,
    ) -> None:
        self._mcp_backend = mcp_backend
        self._server_factory = server_factory
        self._server: MCPServer | None = None
        self.routes: dict[str, Route] = {}
        #: Called with the session id when a tools/call starts (the brain counts them, so a
        #: retry never repeats an action that already ran, even after the adapter died).
        self.on_call: Callable[[str], None] = lambda _session_id: None
        #: The ``policy.approve_list`` token of the request's turn (None: no list approved).
        self.approval: Callable[[RequestContext], str | None] = lambda _req: None
        #: Waits while voice pauses the turn; False when the request was cancelled meanwhile.
        self.step_allowed: Callable[[RequestContext], Awaitable[bool]] = _always

    @property
    def server(self) -> MCPServer:
        if self._server is None:
            self._server = self._server_factory()
        return self._server

    def add(self, server_id: str, route: Route) -> None:
        self.routes[server_id] = route

    def drop_session(self, session_id: str) -> None:
        for sid in [k for k, r in self.routes.items() if r.session_id == session_id]:
            del self.routes[sid]

    def stats_for(self, session_id: str) -> list[ToolStats]:
        return [r.stats for r in self.routes.values() if r.session_id == session_id]

    def reset_stats(self, session_id: str) -> None:
        for r in self.routes.values():
            if r.session_id == session_id:
                r.stats = ToolStats()

    async def handle(
        self,
        server_id: str,
        method: str,
        params: dict[str, Any] | None,
        session_id: str | None,
    ) -> McpResultResponse | McpErrorResponse:
        route = self.routes.get(server_id)
        if route is None:
            return _error(-32002, f"unknown server {server_id}")
        if session_id is not None and route.session_id and session_id != route.session_id:
            log.warning("mcp call for server %s from another session refused", server_id)
            return _error(-32002, "this server belongs to another session")
        params = params or {}
        try:
            if method == "server/discover":
                return McpResultResponse(
                    result={
                        "supportedVersions": [MCP_VERSION],
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": route.server, "version": "1"},
                    }
                )
            if method == "ping":
                return McpResultResponse(result={})
            if method == "tools/list":
                return McpResultResponse(result={"tools": await self._list(route)})
            if method == "tools/call":
                return McpResultResponse(result=await self._call(route, params))
        except Exception:
            log.exception("mcp %s on %s failed", method, route.server)
            return _error(-32603, "internal error")
        return _error(-32601, f"Method not found: {method}")

    async def _list(self, route: Route) -> list[dict[str, Any]]:
        if route.user:
            listed = await self._mcp_backend().list_tools(route.server)
            return [{"name": t.name, "description": t.description, "inputSchema": t.input_schema} for t in listed]
        out: list[dict[str, Any]] = []
        for t in await self.server.list_tools():
            if route.allowed is not None and t.name not in route.allowed:
                continue
            d = t.model_dump(mode="json", by_alias=True, exclude_none=True)
            d["_meta"] = {**(d.get("_meta") or {}), "anthropic/alwaysLoad": True}
            out.append(d)
        return out

    async def _call(self, route: Route, params: dict[str, Any]) -> dict[str, Any]:
        name = str(params.get("name", ""))
        args = params.get("arguments") or {}
        if not isinstance(args, dict):
            args = {}
        req = route.request()
        if req is None:
            return _text_result(
                ToolResult(False, reason="no request is running", next="Wait for the user's request.").to_text()
            )
        route.stats.in_flight += 1  # also while a voice pause holds it: not a silent Claude
        try:
            if not await self.step_allowed(req):
                return _text_result(
                    ToolResult(False, reason="cancelled by the user", next="Stop and say it was cancelled.").to_text()
                )
            route.stats.calls += 1
            self.on_call(route.session_id)
            with runtime.using_request(req), runtime.approving(self.approval(req)):
                if route.user:
                    result = await self._mcp_backend().call_tool(route.server, name, args, req)
                    # Results of the user's servers are written by others (tasks, docs, mail).
                    req.external_text = True
                    text = result.to_text()
                    out = _text_result(text)
                else:
                    if route.allowed is not None and name not in route.allowed:
                        text = ToolResult(False, reason=f"{name} is not available here", next="Stop.").to_text()
                        out = _text_result(text)
                    else:
                        raw = await self.server.call_tool(name, args)
                        out = _redacted(raw.model_dump(mode="json", by_alias=True, exclude_none=True))
                        text = _result_text(out)
                        done = not text.startswith("ok: false")
                        if name in EXTERNAL_TOOLS and done:
                            req.external_text = True
                        # Memory learns a recipe from the calls of a turn that worked (plan 912).
                        runtime.host().bus.post(ToolCalled(turn_id=req.turn_id, tool=name, args=dict(args), ok=done))
        finally:
            route.stats.in_flight -= 1
        if text.startswith("ok: false") and _REFUSED_MARK not in text:
            route.stats.failures += 1
        return out
