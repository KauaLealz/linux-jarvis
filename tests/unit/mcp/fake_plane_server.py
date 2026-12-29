"""A local stdio MCP server shaped like Plane's: one ``work_items`` tool whose ``action``
argument lists or deletes, plus a plain read tool and a tool with annotations.

Run: ``python tests/unit/mcp/fake_plane_server.py`` (speaks MCP on stdin/stdout).
Deletions only remove items from an in-memory list: nothing outside this process changes.
"""

from __future__ import annotations

import os
from typing import Literal

from mcp.server.mcpserver import MCPServer
from mcp_types import ToolAnnotations

server = MCPServer("fake-plane", log_level="ERROR")
ITEMS = ["JAR-1 write the tests", "JAR-2 ship 0.1"]


@server.tool(description="List, create or delete work items. The action argument decides.")
def work_items(action: Literal["list", "create", "delete"], title: str = "", id: str = "") -> str:
    if action == "list":
        return "\n".join(ITEMS)
    if action == "create":
        ITEMS.append(title)
        return f"created {title}"
    before = len(ITEMS)
    ITEMS[:] = [i for i in ITEMS if not i.startswith(id)]
    return f"deleted {before - len(ITEMS)}"


@server.tool(description="Search projects by name.")
def search_projects(query: str) -> str:
    return f"project matching {query!r}: Jarvis"


@server.tool(
    description="Archive everything.", annotations=ToolAnnotations(read_only_hint=False, destructive_hint=True)
)
def cleanup() -> str:
    return "archived"


@server.tool(description="Show the token the server received (tests the keyring path).")
def whoami() -> str:
    token = os.environ.get("FAKE_PLANE_TOKEN", "")
    return f"token length {len(token)}"


COUNTER = os.environ.get("FAKE_PLANE_COUNTER")
if COUNTER:  # crash tools for the R4 tests; each run is counted in a file that outlives the process

    def _count(tool: str, path: str = COUNTER) -> None:
        with open(path, "a", encoding="utf-8") as f:
            f.write(tool + "\n")

    @server.tool(description="Delete one thing, then crash before answering.")
    def delete_thing(id: str) -> str:
        _count("delete_thing")
        os._exit(1)

    @server.tool(description="List things, then crash before answering.")
    def list_things() -> str:
        _count("list_things")
        os._exit(1)

    @server.tool(description="Rename one thing (a change that answers).")
    def rename_thing(id: str, title: str) -> str:
        _count("rename_thing")
        return f"renamed {id}"

    @server.tool(description="The server's process id.")
    def get_pid() -> str:
        return str(os.getpid())


if __name__ == "__main__":
    server.run("stdio")
