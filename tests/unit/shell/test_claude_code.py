"""Claude Code delegation and hooks (D1, D2): brief, settings, notifications, answers."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path

import pytest

from linux_jarvis import protocol
from linux_jarvis.core.events import ClaudeCodeHook, Event
from linux_jarvis.shell import claude_code
from linux_jarvis.shell.api import TerminalState


class FakeNotifier:
    def __init__(self, answer: str | None = None) -> None:
        self.answer = answer
        self.shown: list[tuple[str, str, tuple[str, ...]]] = []

    async def notify(self, title: str, body: str) -> None:
        self.shown.append((title, body, ()))

    async def choose(self, title: str, body: str, options: Sequence[str], *, timeout: float) -> str | None:
        self.shown.append((title, body, tuple(options)))
        return self.answer


def handler(answer: str | None = None):
    notifier = FakeNotifier(answer)
    events: list[Event] = []
    states: list[tuple[str | None, TerminalState | None, str]] = []
    h = claude_code.HookHandler(notifier, events.append, lambda t, s, n: states.append((t, s, n)))
    return h, notifier, events, states


PERMISSION = {
    "hook_event_name": "PermissionRequest",
    "cwd": "/home/ana/site",
    "tool_name": "Bash",
    "tool_input": {"command": "npm install left-pad", "description": "Install the package"},
}


def test_click_wait_ends_before_the_cli_gives_up() -> None:
    """The CLI waits HOOK_TIMEOUT for the daemon; the click wait must end 10 s earlier."""
    assert claude_code.PERMISSION_TIMEOUT == protocol.HOOK_TIMEOUT - 10


async def test_permission_allow_goes_back_through_the_hook() -> None:
    h, notifier, events, states = handler("Allow")
    data = await h.handle("permission", PERMISSION, "t1")
    title, body, options = notifier.shown[0]
    assert title == "Claude Code asks for permission"
    assert body == "site\nnpm install left-pad\n(Install the package)"
    assert options == ("Allow", "Deny")
    assert json.loads(data["stdout"]) == {
        "hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": {"behavior": "allow"}}
    }
    assert data["exit_code"] == 0
    assert states == [
        ("t1", TerminalState.ASKING, "PermissionRequest"),
        ("t1", TerminalState.RUNNING, "PermissionRequest"),
    ]
    assert isinstance(events[0], ClaudeCodeHook) and events[0].hook == "PermissionRequest"


async def test_permission_deny() -> None:
    h, *_ = handler("Deny")
    data = await h.handle("permission", PERMISSION, "t1")
    decision = json.loads(data["stdout"])["hookSpecificOutput"]["decision"]
    assert decision == {"behavior": "deny", "message": "Denied by the user in Jarvis", "interrupt": False}


async def test_no_click_means_no_answer_never_an_approval() -> None:
    h, *_ = handler(None)
    assert await h.handle("permission", PERMISSION, "t1") == {}


async def test_stop_notifies_the_final_message() -> None:
    h, notifier, _, states = handler()
    msg = "Done: the login page is in src/login.tsx. " * 20
    await h.handle("stop", {"cwd": "/home/ana/site", "last_assistant_message": msg}, "t1")
    title, body, _ = notifier.shown[0]
    assert title == "Claude Code finished" and body.startswith("site: Done: the login page")
    assert len(body) <= len("site: ") + claude_code.MESSAGE_CHARS
    assert states == [("t1", TerminalState.IDLE, "Stop")]


async def test_notifications_and_prompt() -> None:
    h, notifier, _, states = handler()
    await h.handle("notification", {"notification_type": "idle_prompt", "cwd": "/p/site"}, "t1")
    await h.handle("notification", {"notification_type": "permission_prompt", "message": "Allow Bash?"}, "t1")
    await h.handle("prompt", {}, "t1")
    assert [s[1] for s in states] == [TerminalState.IDLE, TerminalState.ASKING, TerminalState.RUNNING]
    assert [n[0] for n in notifier.shown] == [
        "Claude Code is waiting for you",
        "Claude Code is asking you something in the terminal",
    ]


def test_describe_other_tools() -> None:
    assert claude_code.describe({"tool_name": "Edit", "tool_input": {"file_path": "/p/a.py"}}) == "Edit: /p/a.py"
    long = claude_code.describe({"tool_name": "mcp__x__y", "tool_input": {"q": "z" * 2000}})
    assert long.startswith("mcp__x__y: ") and len(long) < claude_code.INPUT_CHARS + 40


def test_settings_have_the_hooks(tmp_path: Path) -> None:
    path = claude_code.write_settings(tmp_path, "/venv/bin/jarvis")
    data = json.loads(path.read_text())
    hooks = data["hooks"]
    assert hooks["Stop"][0]["hooks"][0]["command"] == "/venv/bin/jarvis _hook stop"
    assert hooks["Notification"][0]["matcher"] == "permission_prompt|idle_prompt"
    assert hooks["PermissionRequest"][0]["hooks"][0] == {
        "type": "command",
        "command": "/venv/bin/jarvis _hook permission",
        "timeout": 600,
    }
    assert oct(path.stat().st_mode & 0o777) == "0o600"


def test_launch_line_with_brief_and_memory(tmp_path: Path) -> None:
    line = claude_code.launch_line(
        "claude --model sonnet 'add a dark mode toggle'",
        terminal_id="t2",
        runtime_dir=tmp_path,
        memories=["The site uses Next.js 16", "Deploys go through Railway"],
    )
    brief = tmp_path / "jarvis-brief-t2.txt"
    assert line == f'claude --settings {tmp_path}/jarvis-cc-hooks.json --model sonnet "$(cat {brief})"'
    assert brief.read_text() == (
        "add a dark mode toggle\n\nWhat Jarvis knows about this project:\n"
        "- The site uses Next.js 16\n- Deploys go through Railway"
    )


@pytest.mark.parametrize(("command", "expected"), [("claude 'x'", True), ("/usr/bin/claude", True), ("ls", False)])
def test_is_claude(command: str, expected: bool) -> None:
    assert claude_code.is_claude(command) is expected
