"""Where the ACP adapter and Claude Code live, and the environment the adapter gets.

The adapter is the Node-free ``claude-agent-acp`` release binary (0.120.1, see
docs/dev/libraries-claude.md section 1). Search order:

1. ``JARVIS_ACP_ADAPTER``: a full command line (development and tests: a fake adapter);
2. ``<data>/acp/claude-agent-acp`` (where the installer unpacks the release archive);
3. ``<data>/models/claude-agent-acp``;
4. ``claude-agent-acp`` on PATH.

The child never gets ``ANTHROPIC_API_KEY`` or any token: ``acp.spawn_agent_process`` passes
only HOME LOGNAME PATH SHELL TERM USER plus what ``adapter_env`` returns, and
``adapter_env`` refuses credential names (plan 1702: the login is Claude Code's own).
It also turns off the claude.ai connectors (Google Drive, Gmail, ...) Claude Code would
otherwise fetch for a logged-in user: the plan offers Claude only Jarvis's tools and the
user's servers proxied by Jarvis (plan 1693-1705). Sessions add ``strictMcpConfig``
(brain.py) for the other MCP sources.

Owner: core (K03).
"""

from __future__ import annotations

import os
import pwd
import shlex
import shutil
from collections.abc import Mapping
from pathlib import Path

from linux_jarvis import brand
from linux_jarvis.paths import Paths

ADAPTER_NAME = "claude-agent-acp"
ADAPTER_VERSION = "0.120.1"
OVERRIDE_ENV = brand.env("ACP_ADAPTER")

#: Never forwarded to the adapter: any of them would switch billing away from the plan.
FORBIDDEN_ENV = frozenset(
    {"ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_BASE_URL"}
)


def install_dir(p: Paths) -> Path:
    return p.data_dir / "acp"


def adapter_command(p: Paths, env: Mapping[str, str] | None = None) -> list[str] | None:
    """The command that starts the adapter, or None when it is not installed."""
    env = os.environ if env is None else env
    override = env.get(OVERRIDE_ENV, "").strip()
    if override:
        return shlex.split(override)
    for candidate in (install_dir(p) / ADAPTER_NAME, p.models_dir / ADAPTER_NAME):
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return [str(candidate)]
    found = shutil.which(ADAPTER_NAME)
    return [found] if found else None


def claude_executable(env: Mapping[str, str] | None = None) -> str | None:
    """The user's Claude Code (so the adapter uses their install and login)."""
    env = os.environ if env is None else env
    found = shutil.which("claude", path=env.get("PATH"))
    if found:
        return found
    local = Path(env.get("HOME") or Path.home()) / ".local" / "bin" / "claude"
    return str(local) if local.is_file() and os.access(local, os.X_OK) else None


def adapter_env(p: Paths, env: Mapping[str, str] | None = None) -> dict[str, str]:
    """Extra variables for the adapter process (on top of the SDK's minimal set)."""
    out: dict[str, str] = {
        "CLAUDE_AGENT_ACP_PROTOCOL": "v1",
        "CLAUDE_AGENT_LOGS": str(p.log_dir),
        # code.claude.com/docs/en/env-vars: "false" stops Claude Code fetching claude.ai MCP
        # servers; no settings file can turn them back on.
        "ENABLE_CLAUDEAI_MCP_SERVERS": "false",
    }
    exe = claude_executable(env)
    if exe:
        out["CLAUDE_CODE_EXECUTABLE"] = exe
    assert not FORBIDDEN_ENV & out.keys()
    return out


def work_dir(p: Paths) -> Path:
    """A folder Jarvis controls: the adapter applies the cwd's .claude/settings and hooks."""
    d = p.state_dir / "claude"
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    return d


def user_name() -> str:
    """First name from the account's full name (GECOS), else the login name.

    shortcut: the config has no name option yet; evolve when setup asks the user's name."""
    try:
        entry = pwd.getpwuid(os.getuid())
    except KeyError:
        return ""
    full = entry.pw_gecos.split(",")[0].strip()
    return full.split()[0] if full else entry.pw_name
