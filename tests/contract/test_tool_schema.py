"""The 11 tools' contract as Claude sees it (plan 1745-1826).

The snapshot (tool_schema.json) changes only on purpose: regenerate it with
``JARVIS_UPDATE_SNAPSHOT=1 uv run pytest tests/contract/test_tool_schema.py`` and
review the diff. Changing it means re-running the proof tasks.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from linux_jarvis import tools

SNAPSHOT = Path(__file__).with_name("tool_schema.json")
BUDGET = 5000  # characters of compact JSON, the plan's "5 mil caracteres"

#: Exact input fields per tool, from the plan's table.
FIELDS = {
    "run": ["command", "changes", "cwd", "timeout"],
    "terminal": ["action", "id", "command", "cwd"],
    "open": ["target", "app"],
    "look": ["window", "find", "image"],
    "act": ["steps", "window"],
    "listen": ["action", "app"],
    "remember": ["text", "kind", "about"],
    "recall": ["query", "kind", "limit"],
    "forget": ["id"],
    "recipe": ["action", "name", "params", "steps", "check"],
    "schedule": ["action", "when", "do", "repeat", "id"],
}


async def schema() -> list[dict[str, Any]]:
    server = tools.build_server()
    return [t.model_dump(by_alias=True, exclude_none=True, mode="json") for t in await server.list_tools()]


async def test_exactly_the_eleven_tools_with_the_plans_fields() -> None:
    got = await schema()
    assert [t["name"] for t in got] == list(FIELDS)
    for t in got:
        assert list(t["inputSchema"]["properties"]) == FIELDS[t["name"]], t["name"]
        assert t["description"].strip()


async def test_contract_fits_the_budget() -> None:
    size = len(json.dumps(await schema(), ensure_ascii=False, separators=(",", ":")))
    assert size <= BUDGET, f"tool contract is {size} chars, budget {BUDGET}"


async def test_snapshot() -> None:
    got = json.dumps(await schema(), ensure_ascii=False, indent=1) + "\n"
    if os.environ.get("JARVIS_UPDATE_SNAPSHOT") == "1" or not SNAPSHOT.exists():
        SNAPSHOT.write_text(got)
    assert got == SNAPSHOT.read_text(), "tool schema changed: review and regenerate the snapshot"


async def test_descriptions_never_hard_code_the_brand() -> None:
    from linux_jarvis import brand

    for t in await schema():
        assert brand.NAME not in t["description"], t["name"]
