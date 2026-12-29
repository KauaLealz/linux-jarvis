"""The 11 tools Claude can call: thin functions that check policy, then call a backend.

Only this package may call the modules that act on the computer (desktop, shell,
audio capture, vault, browser), and always through ``runtime.authorized`` (policy).
tests/test_import_boundaries.py enforces it. Plan: lines 1745-1826.

* ``build_server()`` -> the in-process MCP server (official ``mcp`` library); the
  schema comes from the typed functions. Core (K03) attaches it to the ACP session.
* ``await call(name, args)`` -> in-process call for recipes, direct commands and
  schedule, with the same policy checks. Use ``runtime.using_request(req)`` to set
  the request it belongs to.

One file per tool; owners in AGENTS.md. This file, runtime.py, result.py and
backends.py are shared contracts (owner: foundation, K02).
"""

from __future__ import annotations

import importlib
import inspect
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from mcp.server.mcpserver import MCPServer

    from linux_jarvis.tools.result import ToolResult

#: Tool name -> module (in the order Claude sees them).
TOOL_MODULES: dict[str, str] = {
    "run": "linux_jarvis.tools.run",
    "terminal": "linux_jarvis.tools.terminal",
    "open": "linux_jarvis.tools.open",
    "look": "linux_jarvis.tools.look",
    "act": "linux_jarvis.tools.act",
    "listen": "linux_jarvis.tools.listen",
    "remember": "linux_jarvis.tools.remember",
    "recall": "linux_jarvis.tools.recall",
    "forget": "linux_jarvis.tools.forget",
    "recipe": "linux_jarvis.tools.recipe",
    "schedule": "linux_jarvis.tools.schedule",
}
TOOL_NAMES: tuple[str, ...] = tuple(TOOL_MODULES)

SERVER_NAME = "tools"


def tool_function(name: str) -> Callable[..., Any]:
    return importlib.import_module(TOOL_MODULES[name]).TOOL


def build_server() -> MCPServer:
    """The MCP server with the 11 tools. Call ``runtime.install(host)`` first."""
    from mcp.server.mcpserver import MCPServer

    server: MCPServer = MCPServer(SERVER_NAME, log_level=None, warn_on_duplicate_tools=True)
    for name in TOOL_NAMES:
        server.add_tool(tool_function(name), name=name, structured_output=False)
    return server


async def call(name: str, args: dict[str, Any]) -> ToolResult:
    """Call a tool in-process; returns the ToolResult (never raises for tool errors)."""
    from linux_jarvis.tools.result import fail

    if name not in TOOL_MODULES:
        return fail(f"unknown tool {name}", f"Use one of: {', '.join(TOOL_NAMES)}.")
    fn = tool_function(name)
    try:
        inspect.signature(fn).bind(**args)
    except TypeError as exc:
        return fail(f"bad arguments for {name}: {exc}", "Fix the arguments.")
    result_fn: Callable[..., Awaitable[ToolResult]] = getattr(fn, "result")  # set by runtime.tool  # noqa: B009
    return await result_fn(**args)
