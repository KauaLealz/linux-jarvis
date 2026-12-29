"""Claude Code in a visible terminal, and its hooks (plan 2070-2079; D1, D2).

1. ``terminal open`` with ``claude "<task>"`` in a project folder: Jarvis adds what
   its memory knows about the project to the task (the brief), writes it to a file and
   types ``claude --settings <hooks file> "$(cat <brief file>)"`` in the terminal.
2. The settings add hooks that call ``jarvis _hook <event>`` (cli.py). The CLI sends
   the socket command ``hook`` and prints what the daemon answers.
3. ``PermissionRequest`` becomes a notification with the exact command and the Allow
   and Deny buttons. Only the user's click answers it; Jarvis never approves anything
   by itself, in any mode. No click in time: no answer, so Claude Code shows its own
   dialog in the terminal.
4. ``Stop`` brings the final message as a notification.

``UserPromptSubmit`` is a fourth hook beyond the plan: it tells Jarvis that Claude Code
is working again after it stopped (state "running"); it prints nothing.
"""

from __future__ import annotations

import json
import logging
import os
import shlex
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from linux_jarvis import brand, i18n, protocol
from linux_jarvis.core.events import ClaudeCodeHook, Event
from linux_jarvis.shell.api import TerminalState
from linux_jarvis.shell.notify import Notifier

log = logging.getLogger(__name__)

i18n.register(
    "shell.claude",
    {
        "en": {
            "shell.cc.permission.title": "Claude Code asks for permission",
            "shell.cc.permission.body": "{project}\n{what}",
            "shell.cc.allow": "Allow",
            "shell.cc.deny": "Deny",
            "shell.cc.denied": "Denied by the user in {name}",
            "shell.cc.stop.title": "Claude Code finished",
            "shell.cc.stop.body": "{project}: {message}",
            "shell.cc.idle.title": "Claude Code is waiting for you",
            "shell.cc.asking.title": "Claude Code is asking you something in the terminal",
            "shell.cc.exited.title": "Claude Code closed before finishing",
            "shell.cc.exited.body": "{project}: terminal {id}. Look at the terminal to see what happened.",
            "shell.cc.brief.memory": "What {name} knows about this project:",
        },
        "pt": {
            "shell.cc.permission.title": "O Claude Code pede permissão",
            "shell.cc.permission.body": "{project}\n{what}",
            "shell.cc.allow": "Permitir",
            "shell.cc.deny": "Negar",
            "shell.cc.denied": "Negado pela pessoa no {name}",
            "shell.cc.stop.title": "O Claude Code terminou",
            "shell.cc.stop.body": "{project}: {message}",
            "shell.cc.idle.title": "O Claude Code está esperando você",
            "shell.cc.asking.title": "O Claude Code está perguntando algo no terminal",
            "shell.cc.exited.title": "O Claude Code fechou antes de terminar",
            "shell.cc.exited.body": "{project}: terminal {id}. Veja o terminal para saber o que houve.",
            "shell.cc.brief.memory": "O que o {name} sabe deste projeto:",
        },
    },
)

#: Seconds the permission notification waits for a click: 10 s less than ``jarvis _hook``
#: waits for the daemon (protocol.HOOK_TIMEOUT); Claude Code waits 600 s. Without a
#: click Claude Code asks in the terminal.
PERMISSION_TIMEOUT = protocol.HOOK_TIMEOUT - 10
#: Characters of the final message shown in the notification.
MESSAGE_CHARS = 300
#: Characters of a non-shell tool input shown in the permission notification.
INPUT_CHARS = 600
#: Memory items added to the brief.
MEMORY_ITEMS = 5

SETTINGS_NAME = f"{brand.SLUG}-cc-hooks.json"


def jarvis_command() -> str:
    """The ``jarvis`` executable next to this Python (the venv or the installed tool)."""
    beside = Path(sys.executable).with_name(brand.SLUG)
    if beside.is_file() and os.access(beside, os.X_OK):
        return shlex.quote(str(beside))
    return f"{shlex.quote(sys.executable)} -m linux_jarvis.cli"


def hook_settings(jarvis: str) -> dict[str, Any]:
    """The ``--settings`` JSON (field names verified, libraries-claude.md section 6)."""

    def cmd(event: str, **extra: Any) -> list[dict[str, Any]]:
        return [{"hooks": [{"type": "command", "command": f"{jarvis} _hook {event}", **extra}]}]

    return {
        "hooks": {
            "Stop": cmd("stop"),
            "Notification": [{"matcher": "permission_prompt|idle_prompt", **cmd("notification")[0]}],
            "PermissionRequest": [{"matcher": "*", **cmd("permission", timeout=600)[0]}],
            "UserPromptSubmit": cmd("prompt"),
        }
    }


def write_settings(runtime_dir: Path, jarvis: str | None = None) -> Path:
    runtime_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = runtime_dir / SETTINGS_NAME
    _write_private(path, json.dumps(hook_settings(jarvis or jarvis_command()), indent=1))
    return path


def _write_private(path: Path, text: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)


def is_claude(command: str) -> bool:
    try:
        argv = shlex.split(command)
    except ValueError:
        return False
    return bool(argv) and os.path.basename(argv[0]) == "claude"


def split_claude(command: str) -> tuple[list[str], str]:
    """``claude --model x "task"`` -> (["--model", "x"], "task")."""
    from linux_jarvis.shell.commands import CLAUDE_FLAGS_WITH_VALUE

    argv = shlex.split(command)[1:]
    flags: list[str] = []
    task_parts: list[str] = []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a.startswith("-"):
            flags.append(a)
            if a in CLAUDE_FLAGS_WITH_VALUE and i + 1 < len(argv):
                flags.append(argv[i + 1])
                i += 1
        else:
            task_parts.append(a)
        i += 1
    return flags, " ".join(task_parts)


def build_brief(task: str, memories: Sequence[str]) -> str:
    """The task plus what Jarvis's memory knows about the project (D1)."""
    brief = task.strip()
    if memories:
        lines = "\n".join(f"- {m.strip()}" for m in memories if m.strip())
        brief += f"\n\n{i18n.t('shell.cc.brief.memory')}\n{lines}"
    return brief


def launch_line(command: str, *, terminal_id: str, runtime_dir: Path, memories: Sequence[str]) -> str:
    """What to type in the terminal to start Claude Code with the hooks and the brief."""
    settings = write_settings(runtime_dir)
    flags, task = split_claude(command)
    parts = ["claude", "--settings", shlex.quote(str(settings)), *map(shlex.quote, flags)]
    if task:
        brief_file = runtime_dir / f"{brand.SLUG}-brief-{terminal_id}.txt"
        _write_private(brief_file, build_brief(task, memories))
        parts.append(f'"$(cat {shlex.quote(str(brief_file))})"')
    return " ".join(parts)


# --------------------------------------------------------------------------- hooks


def describe(payload: Mapping[str, Any]) -> str:
    """The exact thing Claude Code asks to do."""
    tool = str(payload.get("tool_name", "?"))
    tin = payload.get("tool_input")
    tin = tin if isinstance(tin, Mapping) else {}
    if tool == "Bash" and tin.get("command"):
        text = str(tin["command"])
        if tin.get("description"):
            text += f"\n({tin['description']})"
        return text
    for key in ("file_path", "notebook_path", "url", "path", "pattern"):
        if tin.get(key):
            return f"{tool}: {tin[key]}"
    body = json.dumps(dict(tin), ensure_ascii=False)
    return f"{tool}: {body[:INPUT_CHARS]}{'…' if len(body) > INPUT_CHARS else ''}"


def _project(payload: Mapping[str, Any]) -> str:
    cwd = str(payload.get("cwd") or "")
    return os.path.basename(cwd.rstrip("/")) or cwd or "?"


def permission_answer(allow: bool) -> str:
    decision: dict[str, Any] = {"behavior": "allow"}
    if not allow:
        decision = {"behavior": "deny", "message": i18n.t("shell.cc.denied"), "interrupt": False}
    return json.dumps({"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": decision}})


EVENTS = {
    "stop": "Stop",
    "notification": "Notification",
    "permission": "PermissionRequest",
    "permissionrequest": "PermissionRequest",
    "prompt": "UserPromptSubmit",
    "userpromptsubmit": "UserPromptSubmit",
}


class HookHandler:
    """Daemon side of ``jarvis _hook``: the socket command ``hook``."""

    def __init__(
        self,
        notifier: Notifier,
        post: Callable[[Event], None],
        set_state: Callable[[str | None, TerminalState | None, str], None],
    ) -> None:
        self.notifier = notifier
        self.post = post
        self.set_state = set_state
        self.pending: set[str] = set()  # terminals with a permission notification open

    async def handle(self, event: str, payload: Mapping[str, Any], terminal: str | None) -> dict[str, Any]:
        name = EVENTS.get(event.replace("_", "").lower(), event)
        payload = payload if isinstance(payload, Mapping) else {}
        self.post(ClaudeCodeHook(hook=name, terminal_id=terminal, payload=dict(payload)))
        project = _project(payload)
        if name == "Stop":
            self.set_state(terminal, TerminalState.IDLE, name)
            message = str(payload.get("last_assistant_message") or "").strip()
            if len(message) > MESSAGE_CHARS:
                message = message[: MESSAGE_CHARS - 1] + "…"
            await self.notifier.notify(
                i18n.t("shell.cc.stop.title"), i18n.t("shell.cc.stop.body", project=project, message=message)
            )
            return {}
        if name == "UserPromptSubmit":
            self.set_state(terminal, TerminalState.RUNNING, name)
            return {}
        if name == "Notification":
            kind = payload.get("notification_type")
            if kind == "idle_prompt":
                self.set_state(terminal, TerminalState.IDLE, name)
                await self.notifier.notify(i18n.t("shell.cc.idle.title"), project)
            elif kind == "permission_prompt" and (terminal or "") not in self.pending:
                # The terminal dialog is showing (our notification timed out or was dismissed).
                self.set_state(terminal, TerminalState.ASKING, name)
                await self.notifier.notify(i18n.t("shell.cc.asking.title"), str(payload.get("message") or project))
            return {}
        if name == "PermissionRequest":
            return await self._permission(payload, terminal, project)
        return {}

    async def _permission(self, payload: Mapping[str, Any], terminal: str | None, project: str) -> dict[str, Any]:
        allow, deny = i18n.t("shell.cc.allow"), i18n.t("shell.cc.deny")
        key = terminal or ""
        self.pending.add(key)
        self.set_state(terminal, TerminalState.ASKING, "PermissionRequest")
        try:
            choice = await self.notifier.choose(
                i18n.t("shell.cc.permission.title"),
                i18n.t("shell.cc.permission.body", project=project, what=describe(payload)),
                [allow, deny],
                timeout=PERMISSION_TIMEOUT,
            )
        finally:
            self.pending.discard(key)
        if choice is None:
            log.info("permission request not answered; Claude Code asks in its terminal")
            return {}
        self.set_state(terminal, TerminalState.RUNNING, "PermissionRequest")
        return {"stdout": permission_answer(choice == allow), "exit_code": 0}
