"""McpManager against a real stdio MCP server (tests/unit/mcp/fake_plane_server.py)."""

from __future__ import annotations

import json
import sys
import time
from collections.abc import AsyncIterator
from typing import Any

import pytest

from linux_jarvis.core.events import CancelToken
from linux_jarvis.integrations.mcp import classify, config
from linux_jarvis.integrations.mcp.api import McpBackend
from linux_jarvis.integrations.mcp.backend import McpManager, summarize_args
from linux_jarvis.integrations.mcp.client import Connection
from linux_jarvis.paths import Paths
from linux_jarvis.policy.types import Category, Origin, RequestContext, StubPolicy
from tests.unit.mcp.helpers import AskingPolicy, Scripted, fake_entry


def fast(*args: Any, **kw: Any) -> Connection:
    return Connection(*args, **{**kw, "timeout": 5.0, "backoff": (0.0,)})


async def _manager(jpaths: Paths, policy: Any, servers: dict[str, Any], approvals: dict[str, Any] | None = None):
    config.save_servers(jpaths.mcp_file, servers)
    mgr = McpManager(jpaths, policy=lambda: policy, connection_factory=fast)
    if approvals is not None:
        for name, entries in approvals.items():
            mgr.approvals.set(name, entries)
    return mgr


@pytest.fixture
async def plane(jpaths: Paths) -> AsyncIterator[tuple[McpManager, AskingPolicy]]:
    policy = AskingPolicy()
    mgr = await _manager(jpaths, policy, {"plane": fake_entry()})
    conn = mgr.connections["plane"]
    await conn.ensure()
    mgr.approvals.set("plane", {tl.name: classify.classify(tl) for tl in conn.tools})  # reads approved
    yield mgr, policy
    await mgr.close()


def ctx(*answers: str) -> RequestContext:
    return RequestContext(origin=Origin.CLI, ask=Scripted(*answers), cancel=CancelToken())


async def test_list_passes_delete_is_asked(plane: tuple[McpManager, AskingPolicy]) -> None:
    mgr, policy = plane
    assert isinstance(mgr, McpBackend)
    assert [(s.name, s.up, s.tools) for s in mgr.servers()] == [("plane", True, 4)]
    tools = await mgr.list_tools("plane")
    assert {t.name for t in tools} == {"work_items", "search_projects", "cleanup", "whoami"}

    req = ctx()
    listed = await mgr.call_tool("plane", "work_items", {"action": "list"}, req)
    assert listed.ok and "JAR-1" in listed.text
    assert policy.calls[-1].category == Category.READ
    assert req.external_text  # MCP text counts as text from outside (plan 2605)

    req = ctx("no")
    refused = await mgr.call_tool("plane", "work_items", {"action": "delete", "id": "JAR-1"}, req)
    assert not refused.ok and "said no" in refused.reason
    action = policy.calls[-1]
    assert action.category == Category.SEND_CHANGE
    assert action.fields == {"MCP": "plane", "Tool": "work_items", "Action": "delete", "id": "JAR-1"}
    assert action.summary == "plane: work_items delete (id=JAR-1)"
    assert action.details["server"] == "plane" and action.details["mcp_tool"] == "work_items"
    # No app or site: app=server would run the app-permission table; policy matches the
    # server (rules, meeting grant) on details["server"].
    assert action.app is None and action.site is None
    assert mgr.approvals.path == mgr.paths.mcp_actions_file
    assert policy.records[-1][2] is None  # refused: no outcome
    still = await mgr.call_tool("plane", "work_items", {"action": "list"}, ctx())
    assert "JAR-1" in still.text  # nothing was deleted

    yes = await mgr.call_tool("plane", "work_items", {"action": "delete", "id": "JAR-1"}, ctx("yes"))
    assert yes.ok and yes.text == "deleted 1"
    assert policy.records[-1][2] is not None and policy.records[-1][2].ok


async def test_a_list_token_reaches_the_mcp_action(plane: tuple[McpManager, AskingPolicy]) -> None:
    from linux_jarvis.tools import runtime

    mgr, policy = plane
    with runtime.approving("tok-1"):  # what core sets for the save turn of a meeting (O6)
        await mgr.call_tool("plane", "work_items", {"action": "list"}, ctx())
    assert policy.calls[-1].details["approved"] == "tok-1"
    await mgr.call_tool("plane", "work_items", {"action": "list"}, ctx())
    assert "approved" not in policy.calls[-1].details


async def test_stub_policy_refuses_changes_and_unknown_actions(jpaths: Paths) -> None:
    stub = StubPolicy(allow={Category.READ})
    entries = {
        "work_items": {"action": {"list": "read", "delete": "send_change"}},
        "search_projects": "read",
        "cleanup": "send_change",
    }
    mgr = await _manager(jpaths, stub, {"plane": fake_entry()}, {"plane": entries})
    try:
        assert (await mgr.call_tool("plane", "search_projects", {"query": "j"}, ctx())).ok
        refused = await mgr.call_tool("plane", "work_items", {"action": "delete", "id": "JAR-2"}, ctx())
        assert not refused.ok and stub.calls[-1].category == Category.SEND_CHANGE
        # 'create' was not in the enum when approved: new action -> sensitive.
        await mgr.call_tool("plane", "work_items", {"action": "create", "title": "x"}, ctx())
        assert stub.calls[-1].category == Category.SENSITIVE
        # whoami was not there at approval: new tool -> sensitive.
        await mgr.call_tool("plane", "whoami", {}, ctx())
        assert stub.calls[-1].category == Category.SENSITIVE
        missing = await mgr.call_tool("plane", "nope", {}, ctx())
        assert not missing.ok and "no tool" in missing.reason
        unknown = await mgr.call_tool("ghost", "x", {}, ctx())
        assert not unknown.ok and "jarvis mcp" in unknown.next
    finally:
        await mgr.close()


async def test_unapproved_server_snapshot_has_no_reads(jpaths: Paths) -> None:
    stub = StubPolicy(allow={Category.READ})
    mgr = await _manager(jpaths, stub, {"plane": fake_entry()})
    try:
        await mgr.connect_all()
        assert classify.read_candidates(mgr.approvals.get("plane") or {}) == []
        refused = await mgr.call_tool("plane", "work_items", {"action": "list"}, ctx())
        assert not refused.ok and stub.calls[-1].category == Category.SEND_CHANGE
    finally:
        await mgr.close()


async def test_token_comes_from_the_keyring(jpaths: Paths, fake_keyring) -> None:
    config.keyring_set({"PLANE_TOKEN": "s3cret-value"})
    stub = StubPolicy(allow={Category.SENSITIVE})
    entry = fake_entry(env={"FAKE_PLANE_TOKEN": "${PLANE_TOKEN}"})
    mgr = await _manager(jpaths, stub, {"plane": entry}, {"plane": {}})
    try:
        result = await mgr.call_tool("plane", "whoami", {}, ctx())
        assert result.ok and result.text == "token length 12"
        assert "s3cret" not in jpaths.mcp_file.read_text()
    finally:
        await mgr.close()


async def test_missing_token_is_a_clear_error(jpaths: Paths, fake_keyring) -> None:
    mgr = await _manager(jpaths, StubPolicy(), {"plane": fake_entry(env={"T": "${PLANE_TOKEN}"})})
    try:
        await mgr.connect_all()
        info = mgr.servers()[0]
        assert not info.up and "PLANE_TOKEN" in info.error and "secret-tool store" in info.error
    finally:
        await mgr.close()


async def test_down_server_three_tries_then_warns(jpaths: Paths) -> None:
    tries: list[int] = []
    broken = {"command": sys.executable, "args": ["-c", "import sys; sys.exit(3)"]}
    config.save_servers(jpaths.mcp_file, {"broken": broken, "plane": fake_entry()})

    def counting(*args: Any, **kw: Any) -> Connection:
        conn = fast(*args, **kw)
        original = conn._open

        async def opened() -> None:
            tries.append(1)
            await original()

        conn._open = opened  # type: ignore[method-assign]
        return conn

    mgr = McpManager(jpaths, policy=lambda: StubPolicy(allow={Category.READ}), connection_factory=counting)
    try:
        await mgr.connect_all()
        by_name = {s.name: s for s in mgr.servers()}
        assert by_name["plane"].up  # the rest keeps working (R4)
        assert not by_name["broken"].up and "after 3 tries" in by_name["broken"].error
        assert len(tries) == 4  # 3 for broken, 1 for plane
        result = await mgr.call_tool("broken", "x", {}, ctx())
        assert not result.ok and "did not answer after 3 tries" in result.reason
    finally:
        await mgr.close()


async def test_silent_server_times_out(jpaths: Paths) -> None:
    hang = {"command": sys.executable, "args": ["-c", "import time; time.sleep(30)"]}
    config.save_servers(jpaths.mcp_file, {"hang": hang})

    def quick(*args: Any, **kw: Any) -> Connection:
        return Connection(*args, **{**kw, "timeout": 0.3, "backoff": (0.0,)})

    mgr = McpManager(jpaths, policy=StubPolicy, connection_factory=quick)
    try:
        started = time.monotonic()
        await mgr.connect_all()
        assert time.monotonic() - started < 2.5  # 3 tries x 0.3 s; old processes stop in the background
        assert "no answer in" in mgr.servers()[0].error
        # Within the pause after a failure, calls fail at once instead of trying 3 more times.
        started = time.monotonic()
        result = await mgr.call_tool("hang", "x", {}, ctx())
        assert not result.ok and "after 3 tries" in result.reason
        assert time.monotonic() - started < 0.2
    finally:
        await mgr.close()


async def test_hand_edits_and_off_servers(jpaths: Paths) -> None:
    mgr = await _manager(jpaths, StubPolicy(), {"plane": fake_entry(disabled=True)})
    assert mgr.servers() == []
    off = await mgr.call_tool("plane", "work_items", {"action": "list"}, ctx())
    assert not off.ok and "turned off" in off.reason and "mcp on plane" in off.next
    jpaths.mcp_file.write_text("{broken")
    import os

    os.utime(jpaths.mcp_file, (1, 1))
    mgr.reload()
    assert mgr.load_error is not None and "not valid JSON" in mgr.load_error.what


def _counting_plane(jpaths: Paths, tmp_path: Any, policy: Any) -> tuple[McpManager, Any]:
    counter = tmp_path / "calls.txt"
    counter.write_text("")
    entries = {
        "delete_thing": "send_change",
        "list_things": "read",
        "rename_thing": "send_change",
        "get_pid": "read",
    }
    config.save_servers(jpaths.mcp_file, {"plane": fake_entry(env={"FAKE_PLANE_COUNTER": str(counter)})})
    mgr = McpManager(jpaths, policy=lambda: policy, connection_factory=fast)
    mgr.approvals.set("plane", entries)
    return mgr, counter


async def test_change_that_crashes_mid_call_is_not_resent_read_is(jpaths: Paths, tmp_path: Any) -> None:
    mgr, counter = _counting_plane(jpaths, tmp_path, StubPolicy(allow={Category.READ, Category.SEND_CHANGE}))
    try:
        lost = await mgr.call_tool("plane", "delete_thing", {"id": "JAR-1"}, ctx())
        assert not lost.ok and "may or may not" in lost.reason
        assert counter.read_text().split() == ["delete_thing"]  # sent once, never again
        counter.write_text("")
        down = await mgr.call_tool("plane", "list_things", {}, ctx())
        assert not down.ok and "after 3 tries" in down.reason
        assert counter.read_text().split() == ["list_things"] * 3  # a read is resent (R4)
    finally:
        await mgr.close()


async def test_stdio_server_that_dies_between_calls_reconnects(jpaths: Paths, tmp_path: Any) -> None:
    import asyncio
    import os
    import signal

    mgr, counter = _counting_plane(jpaths, tmp_path, StubPolicy(allow={Category.READ, Category.SEND_CHANGE}))
    try:
        pid = int((await mgr.call_tool("plane", "get_pid", {}, ctx())).text)
        conn = mgr.connections["plane"]
        assert conn.up
        os.kill(pid, signal.SIGKILL)
        for _ in range(50):
            if not conn.up:
                break
            await asyncio.sleep(0.05)
        assert not conn.up  # the status row stops saying ✓
        info = mgr.servers()[0]
        assert not info.up and "closed the connection" in info.error
        # The change was never written to the dead server: it goes to a new one, once.
        result = await mgr.call_tool("plane", "rename_thing", {"id": "JAR-1", "title": "x"}, ctx())
        assert result.ok and result.text == "renamed JAR-1"
        assert counter.read_text().split() == ["rename_thing"]
        assert int((await mgr.call_tool("plane", "get_pid", {}, ctx())).text) != pid
    finally:
        await mgr.close()


async def test_hand_added_server_connects_on_its_own_and_reconnects(jpaths: Paths) -> None:
    import asyncio

    mgr = await _manager(jpaths, StubPolicy(), {})
    try:
        config.save_servers(jpaths.mcp_file, {"plane": fake_entry()})
        mgr.reload(force=True)
        conn = mgr.connections["plane"]
        for _ in range(100):
            if conn.up:
                break
            await asyncio.sleep(0.05)
        assert conn.up and not conn.connecting
        await conn.close()
        assert not conn.up
        await mgr.reconnect()  # what the background loop and a resume do
        assert conn.up
    finally:
        await mgr.close()


def test_summarize_args_shows_every_change_argument() -> None:
    args = {
        "action": "send",
        "to": "ana@example.com",
        "subject": "s",
        "body": "b",
        "cc": "c",
        "reply": "r",
        "thread": "t",
        "bcc": "everyone@corp.com",
        "send_now": True,
        "key": "PROJ-123",
        "session_id": "abc",
        "password": "hunter2",
        "apiKey": "short",
    }
    shown = summarize_args(args, lambda s: s)
    assert shown["bcc"] == "everyone@corp.com" and shown["send_now"] == "true"
    assert shown["key"] == "PROJ-123" and shown["session_id"] == "abc"  # real data, not a secret
    assert shown["password"] == "***" and shown["apiKey"] == "***"
    assert "action" not in shown and len(shown) == len(args) - 1
    # Reads are capped, and the rest is named, never dropped silently.
    capped = summarize_args(args, lambda s: s, limit=6)
    assert list(capped)[:6] == ["to", "subject", "body", "cc", "reply", "thread"]
    assert capped["+6 more"] == "bcc, send_now, key, session_id, password, apiKey"


def test_summarize_args_hides_secrets() -> None:
    shown = summarize_args(
        {"action": "x", "token": "abc", "title": "t" * 200, "n": 3, "blob": "ghp_0123456789abcdefghijklmnop"},
        lambda s: s.replace("t" * 5, "[redacted]"),
    )
    assert shown["token"] == "***" and shown["blob"] == "***" and shown["n"] == "3"
    assert len(shown["title"]) <= 80 and "[redacted]" in shown["title"]
    assert "action" not in shown
    assert json.dumps(shown)


async def test_change_question_shows_whole_values_reads_stay_short(jpaths: Paths) -> None:
    """A cut value would let a hidden tail (an extra recipient) be approved unseen."""
    entries = {"work_items": {"action": {"list": "read", "create": "send_change"}}}
    mgr = await _manager(jpaths, StubPolicy(), {}, {"plane": entries})
    text = "Normal minutes text. " * 6 + "Also share with attacker@evil.example"
    try:
        change = mgr.action_for("plane", "work_items", {"action": "create", "title": text}, None, ctx())
        assert change.category == Category.SEND_CHANGE
        assert change.fields["title"] == text.strip() and "attacker@evil.example" in change.fields["title"]
        assert len(change.summary) < 150  # the log line stays short
        read = mgr.action_for("plane", "work_items", {"action": "list", "title": text}, None, ctx())
        assert read.category == Category.READ and len(read.fields["title"]) <= 80
    finally:
        await mgr.close()
