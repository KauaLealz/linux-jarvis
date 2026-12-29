"""Preconditions: what a task needs before it can run, and how the runner checks it.

Three kinds:

* daemon: a subsystem running, Claude logged in, the microphone open. Read from the
  daemon's own ``status`` (so in ``--fake`` only what the fake daemon starts is met);
* machine: a program installed, an MCP server configured. Read from the PC;
* ready: what no program can see without touching your accounts (Gmail logged in Firefox,
  a Meet call going on). You say it is ready with ``--ready gmail,meet``.

An unmet precondition blocks the task with the reason and the fix; it never runs half-ready.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from linux_jarvis.watch.sources import downloads_dir

#: Subsystem names in daemon.SUBSYSTEMS, by the short name tasks use.
SUBSYSTEMS = {
    "policy": "policy",
    "memory": "memory",
    "schedule": "schedule",
    "shell": "shell",
    "desktop": "desktop",
    "vault": "integrations.vault",
    "browser": "integrations.browser",
    "mcp": "integrations.mcp",
    "capture": "audio.capture",
    "voice": "voice",
    "watch": "watch",
}

#: Programs, with the package that brings them on Ubuntu.
PROGRAMS = {
    "tmux": ("tmux", "sudo apt install tmux"),
    "parec": ("parec", "sudo apt install pulseaudio-utils"),
    "rbw": ("rbw", "install rbw (cargo install rbw, or the .deb from its releases)"),
    "libreoffice": ("libreoffice", "sudo apt install libreoffice-writer"),
    "gsettings": ("gsettings", "sudo apt install libglib2.0-bin"),
    "firefox": ("firefox", "install Firefox"),
    "text-editor": ("gnome-text-editor", "sudo apt install gnome-text-editor"),
    "claude": ("claude", "install Claude Code and log in: claude"),
}

#: Things you confirm with --ready <name>.
READY = {
    "gmail": "Gmail open and logged in on Firefox",
    "calendar": "Google Calendar logged in on Firefox, with something on today's agenda",
    "meet": "a Google Meet test call you can start now (with another person or a second device)",
    "video": "a video with speech playing in Firefox (YouTube)",
    "vault-site": "an entry in Vaultwarden for http://127.0.0.1:47624 with user prova24 (rbw unlocked)",
    "outline-doc": "a document in Outline you can check the answer against",
}

MCP_SERVERS = ("plane", "outline")


@dataclass
class Machine:
    """What the preconditions are checked against."""

    status: dict[str, Any] | None  # the daemon's status data; None = not answering
    mcp_file: Path
    ready: set[str] = field(default_factory=set)
    which: Callable[[str], str | None] = shutil.which


def _gtk4() -> bool:
    code = "import gi; gi.require_version('Gtk', '4.0'); from gi.repository import Gtk"
    try:
        return subprocess.run(["/usr/bin/python3", "-c", code], capture_output=True, timeout=20).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _mcp_names(path: Path) -> list[str]:
    try:
        servers = json.loads(path.read_text(encoding="utf-8")).get("mcpServers") or {}
    except (OSError, ValueError, AttributeError):
        return []
    return [str(k).lower() for k in servers]


def unmet(name: str, m: Machine) -> str | None:
    """None when ``name`` is met; otherwise the reason, with the fix."""
    if name in SUBSYSTEMS or name in ("claude-login", "mic"):
        if m.status is None:
            return "the daemon is not running (start it: uv run jarvis)"
        subs = m.status.get("subsystems") or {}
        rows = m.status.get("rows") or {}
        if name == "claude-login":
            core = subs.get("core") or {}
            if core.get("state") != "running":
                return f"core is {core.get('state', 'missing')} (see: uv run jarvis status)"
            if (rows.get("claude") or {}).get("level") == "error":
                return f"Claude is not ready: {(rows.get('claude') or {}).get('text', '')} (run: claude, then /login)"
            return None
        if name == "mic":
            row = rows.get("microphone") or {}
            return None if row.get("level") == "ok" else f"the microphone is not on: {row.get('text', 'no row')}"
        sub = subs.get(SUBSYSTEMS[name]) or {}
        state = sub.get("state", "missing")
        if state != "running":
            why = f": {sub['error']}" if sub.get("error") else ""
            return f"subsystem {SUBSYSTEMS[name]} is {state}{why} (see: uv run jarvis doctor)"
        return None
    if name in PROGRAMS:
        program, fix = PROGRAMS[name]
        return None if m.which(program) else f"{program} is not installed (needs: {fix})"
    if name == "gtk4":
        return None if _gtk4() else "GTK 4 for /usr/bin/python3 is missing (needs: sudo apt install gir1.2-gtk-4.0)"
    if name in MCP_SERVERS:
        if any(name in server for server in _mcp_names(m.mcp_file)):
            return None
        return f"no MCP server named like '{name}' in {m.mcp_file} (add it: uv run jarvis mcp import)"
    if name in READY:
        return None if name in m.ready else f"not confirmed: {READY[name]} (then pass --ready {name})"
    return f"unknown precondition {name!r}"


def blocked(needs: tuple[str, ...], m: Machine) -> list[str]:
    """Every unmet precondition of a task, with its reason."""
    return [f"{n}: {why}" for n in needs if (why := unmet(n, m)) is not None]


def lab_unready(env: Mapping[str, str] | None = None) -> str | None:
    """None when the isolated lab has its own setup (tests/tasks/lab/env.sh); otherwise why not.

    ``--notifications`` runs only in the lab, and the lab shares your HOME: without this its
    Firefox saves into your real ~/Downloads and its tmux server could be your Jarvis's own."""
    env = os.environ if env is None else env
    fix = "source tests/tasks/lab/env.sh inside the lab first (docs/tasks.md)"
    if not env.get("JARVIS_TASKS_LAB"):
        return f"the lab is not set up: {fix}"
    if not env.get("TMUX_TMPDIR"):
        return f"the lab would share your tmux servers in /tmp: {fix}"
    real = Path(env.get("HOME") or Path.home()) / "Downloads"
    if downloads_dir(dict(env)) == real:
        return f"the lab's downloads would land in your real {real}: {fix}"
    profile = Path(env.get("XRE_PROFILE_PATH") or "/nonexistent") / "user.js"
    try:
        has_dir = "browser.download.dir" in profile.read_text(encoding="utf-8")
    except OSError:
        has_dir = False
    if not has_dir:
        return f"the lab's Firefox has no download folder of its own ({profile}): {fix}"
    return None


KNOWN = (*SUBSYSTEMS, "claude-login", "mic", *PROGRAMS, "gtk4", *MCP_SERVERS, *READY)
