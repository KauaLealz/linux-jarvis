"""jarvis mcp import/on/off against a fake ~/.claude.json pointing at the local fake server."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from linux_jarvis.errors import JarvisError
from linux_jarvis.integrations.mcp import config, manage
from linux_jarvis.integrations.mcp.backend import McpManager
from linux_jarvis.integrations.mcp.client import Connection
from linux_jarvis.integrations.mcp.service import McpService
from linux_jarvis.paths import Paths
from linux_jarvis.policy.types import StubPolicy
from linux_jarvis.subsystem import Level
from tests.unit.mcp.helpers import Scripted, fake_entry

TOKEN = "fake_token_0123456789abcdef"


def fast(*args: Any, **kw: Any) -> Connection:
    return Connection(*args, **{**kw, "timeout": 5.0, "backoff": (0.0,)})


@pytest.fixture
async def mgr(jpaths: Paths) -> AsyncIterator[McpManager]:
    m = McpManager(jpaths, policy=StubPolicy, connection_factory=fast)
    yield m
    await m.close()


@pytest.fixture
def claude_json(tmp_path: Path) -> Path:
    path = tmp_path / ".claude.json"
    path.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "plane": fake_entry(env={"FAKE_PLANE_TOKEN": TOKEN, "PLANE_BASE_URL": "https://plane.example.com"}),
                    "Context7": {"type": "http", "url": "https://mcp.context7.example/mcp"},
                },
                "projects": {"/home/u/shop": {"mcpServers": {"stripe": {"command": "npx", "env": {"K": "sk_x"}}}}},
            }
        )
    )
    return path


async def test_import_asks_which_moves_tokens_and_approves_reads(
    mgr: McpManager, claude_json: Path, fake_keyring, jpaths: Paths
) -> None:
    steps: list[tuple[bool, str]] = []

    async def step(ok: bool, text: str) -> None:
        steps.append((ok, text))

    ask = Scripted("yes", "yes", "no", "no")  # plane: on, reads ok; Context7: no; stripe: no
    data = await manage.import_servers(mgr, name=None, ask=ask, step=step, claude_json=claude_json)

    titles = [q.title for q in ask.questions]
    assert titles == [
        "Turn on the MCP server 'plane'?",
        "Let the 2 actions of 'plane' that only read run without asking?",
        "Turn on the MCP server 'Context7'?",
        "Turn on the MCP server 'stripe'?",
    ]
    first = ask.questions[0].fields
    assert first["Type"] == "stdio" and first["From"] == "your user settings"
    assert first["Tokens"] == "1 go to the keyring, never to mcp.json"
    assert TOKEN not in json.dumps([q.fields for q in ask.questions])
    assert ask.questions[1].fields == {"Only read": "work_items list, search_projects"}
    assert ask.questions[3].fields["From"] == "project shop"

    saved = jpaths.mcp_file.read_text()
    assert TOKEN not in saved and "${PLANE_FAKE_PLANE_TOKEN}" in saved and "https://plane.example.com" in saved
    assert fake_keyring.store == {(config.KEYRING_SERVICE, "PLANE_FAKE_PLANE_TOKEN"): TOKEN}
    assert [s["name"] for s in data["servers"]] == ["plane"] and data["servers"][0]["up"]
    assert data["message"].startswith("Turned on: plane.")
    assert steps[0] == (True, "Saved 1 tokens of 'plane' in the keyring")
    assert steps[1] == (True, "'plane' answered with 4 tools")
    approvals = mgr.approvals.get("plane")
    assert approvals is not None and approvals["search_projects"] == "read"
    assert approvals["work_items"] == {"action": {"list": "read", "create": "send_change", "delete": "send_change"}}

    # The token reaches the server from the keyring.
    conn = mgr.connections["plane"]
    result = await conn.call("whoami", {}, repeat_safe=True)
    assert result.content[0].text == f"token length {len(TOKEN)}"  # type: ignore[union-attr]

    again = await manage.import_servers(mgr, name=None, ask=Scripted("no", "no"), claude_json=claude_json)
    assert "'plane' is already in mcp.json." in again["message"]


async def test_import_without_questions_lists_and_explicit_name_enables(
    mgr: McpManager, claude_json: Path, fake_keyring
) -> None:
    listed = await manage.import_servers(mgr, name=None, ask=None, claude_json=claude_json)
    assert listed["found"] == ["plane", "Context7", "stripe"]
    assert "jarvis mcp import <name>" in listed["message"]
    assert listed["servers"] == []

    data = await manage.import_servers(mgr, name="plane", ask=None, claude_json=claude_json)
    assert "every action follows the mode" in data["message"]
    approvals = mgr.approvals.get("plane")
    assert approvals is not None and approvals["search_projects"] == "send_change"

    with pytest.raises(JarvisError) as exc:
        await manage.import_servers(mgr, name="ghost", ask=None, claude_json=claude_json)
    assert exc.value.code == "mcp_unknown"


async def test_on_off(mgr: McpManager, claude_json: Path, fake_keyring, jpaths: Paths) -> None:
    await manage.turn_on(mgr, "plane", ask=Scripted("yes"), claude_json=claude_json)  # imports it
    assert mgr.connections["plane"].up
    off = await manage.turn_off(mgr, "plane")
    assert off["message"] == "'plane' is off." and off["servers"][0]["on"] is False
    assert config.load_servers(jpaths.mcp_file)["plane"]["disabled"] is True
    assert mgr.servers() == []
    on = await manage.turn_on(mgr, "plane", ask=None)
    assert on["message"] == "'plane' is on." and mgr.connections["plane"].up
    assert "disabled" not in config.load_servers(jpaths.mcp_file)["plane"]
    with pytest.raises(JarvisError):
        await manage.turn_off(mgr, "ghost")
    assert manage.list_servers(mgr)["servers"][0]["tools"] == 4


async def test_status_rows(mgr: McpManager, jpaths: Paths, fake_keyring) -> None:
    svc = McpService()
    svc.mgr = mgr
    assert svc.status().rows["mcps"].level == Level.OFF
    config.save_servers(jpaths.mcp_file, {"plane": fake_entry(), "github": fake_entry(env={"T": "${GH_TOKEN}"})})
    mgr.reload(force=True)
    await mgr.connect_all()
    st = svc.status()
    assert st.rows["mcps"].text == "✓ plane  ✗ github (jarvis mcp on github)"
    assert st.level == Level.WARN and "GH_TOKEN" in st.summary and "secret-tool" in st.summary
    checks = await svc.doctor_check()
    assert [(c.name, c.ok) for c in checks] == [("MCP server plane", True), ("MCP server github", False)]
    assert checks[1].fix


async def test_hand_added_server_can_be_turned_on(mgr: McpManager, jpaths: Paths) -> None:
    """Regression: `jarvis mcp on x` right after adding x to mcp.json by hand (KeyError before)."""
    mgr.reload()
    config.save_servers(jpaths.mcp_file, {"plane": fake_entry()})
    data = await manage.turn_on(mgr, "plane", ask=Scripted("yes"))
    assert "'plane' is on." in data["message"] and mgr.connections["plane"].up
    svc = McpService()
    svc.mgr = mgr
    config.save_servers(jpaths.mcp_file, {"plane": fake_entry(), "late": fake_entry()})
    assert "late" in svc.status().rows["mcps"].text  # status notices hand edits
