"""Contract of the user's MCP servers and rules (K08).

The user's MCP servers do NOT go straight to Claude Code: the harness must decide per
action (plan 2451-2453: in Plane the same tool lists and deletes, so the ``action``
argument decides). integrations/mcp connects to each enabled server as an MCP client and
core declares each one in ``session/new`` as an ACP-transport MCP server (see
docs/dev/libraries-claude.md, item 3) named after the server, without ``alwaysLoad``, so
Claude keeps them deferred behind ToolSearch (plan 2444-2445). Every ``tools/call`` that
core receives for them goes to ``call_tool``, which classifies the action, asks policy and
marks the result as external text (plan 2605-2606).

Registered with ``ctx.backends.register("mcp", impl)``.

Owner of this file: foundation (shared contract). integrations/mcp implements it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from linux_jarvis import errors
from linux_jarvis.policy.types import RequestContext

if TYPE_CHECKING:
    from linux_jarvis.tools.result import ToolResult


@dataclass(frozen=True)
class McpTool:
    name: str
    description: str
    input_schema: dict[str, Any]


@dataclass(frozen=True)
class McpServerInfo:
    name: str  # key in ~/.config/jarvis/mcp.json, e.g. "plane"
    up: bool
    tools: int
    error: str = ""  # one line, with the fix, when not up


@runtime_checkable
class McpBackend(Protocol):
    def servers(self) -> list[McpServerInfo]:
        """Enabled servers, for session/new and the status screen."""
        ...

    async def list_tools(self, server: str) -> list[McpTool]: ...

    async def call_tool(self, server: str, tool: str, args: dict[str, Any], ctx: RequestContext) -> ToolResult:
        """Classify, authorize through policy, call with retries (R4), never raise."""
        ...

    def rules_for(self, *, app: str | None, site: str | None, servers: list[str]) -> str:
        """rules.md plus the matching rules/<name>.md files, for the request context (R3)."""
        ...


class NotBuiltMcp:
    def servers(self) -> list[McpServerInfo]:
        return []

    async def list_tools(self, server: str) -> list[McpTool]:
        return []

    async def call_tool(self, server: str, tool: str, args: dict[str, Any], ctx: RequestContext) -> ToolResult:
        raise errors.not_built("feature.mcp")

    def rules_for(self, *, app: str | None, site: str | None, servers: list[str]) -> str:
        return ""
