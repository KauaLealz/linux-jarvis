"""Where every file lives (plan lines 2504-2519).

    ~/.config/jarvis/        config.toml, apps.toml, mcp.json, rules.md, rules/
    ~/.local/share/jarvis/   memory/, jarvis.db, schedule.db, models/
    ~/.local/state/jarvis/   technical log, long outputs, undo copies
    $XDG_RUNTIME_DIR/        the socket

Set ``JARVIS_HOME`` to put all four under one directory (tests, demos):
``$JARVIS_HOME/{config,data,state,run}``.

Stdlib only: the ``stop``/``mute`` fast path imports this module.
Owner: foundation (K02). Shared contract.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from typing import NamedTuple

from linux_jarvis import brand


class Paths(NamedTuple):
    """Immutable. A NamedTuple, not a dataclass: dataclasses costs ~9 ms to import and
    the ``stop`` fast path loads this module."""

    config_dir: Path
    data_dir: Path
    state_dir: Path
    runtime_dir: Path

    # ~/.config/jarvis
    @property
    def config_file(self) -> Path:
        return self.config_dir / "config.toml"

    @property
    def apps_file(self) -> Path:
        return self.config_dir / "apps.toml"

    @property
    def mcp_file(self) -> Path:
        return self.config_dir / "mcp.json"

    @property
    def mcp_actions_file(self) -> Path:
        """What each MCP server's actions were when the user approved them (no secrets)."""
        return self.config_dir / "mcp-actions.json"

    @property
    def rules_file(self) -> Path:
        return self.config_dir / "rules.md"

    @property
    def rules_dir(self) -> Path:
        return self.config_dir / "rules"

    # ~/.local/share/jarvis
    @property
    def memory_dir(self) -> Path:
        return self.data_dir / "memory"

    @property
    def db_file(self) -> Path:
        return self.data_dir / f"{brand.SLUG}.db"

    @property
    def schedule_db(self) -> Path:
        return self.data_dir / "schedule.db"

    @property
    def models_dir(self) -> Path:
        return self.data_dir / "models"

    # ~/.local/state/jarvis
    @property
    def log_dir(self) -> Path:
        """Technical log: one JSON line per event, no screen or speech content, 7 days."""
        return self.state_dir / "log"

    @property
    def outputs_dir(self) -> Path:
        """Long tool outputs (head/tail go to Claude, the rest lives here)."""
        return self.state_dir / "outputs"

    @property
    def undo_dir(self) -> Path:
        """Copies kept so ``jarvis undo`` can restore edited files."""
        return self.state_dir / "undo"

    @property
    def daemon_log(self) -> Path:
        """stdout/stderr of a daemon started by ``jarvis`` outside systemd."""
        return self.state_dir / "daemon.log"

    # $XDG_RUNTIME_DIR
    @property
    def socket(self) -> Path:
        return self.runtime_dir / brand.SOCKET_NAME

    def ensure(self) -> Paths:
        """Create the directories (mode 0700). Returns self."""
        for d in (
            self.config_dir,
            self.data_dir,
            self.state_dir,
            self.runtime_dir,
            self.memory_dir,
            self.log_dir,
            self.outputs_dir,
            self.undo_dir,
        ):
            d.mkdir(mode=0o700, parents=True, exist_ok=True)
        return self


def resolve(env: Mapping[str, str] | None = None) -> Paths:
    """Compute the paths from the environment (``os.environ`` by default)."""
    env = os.environ if env is None else env
    home_override = env.get(brand.env("HOME"))
    if home_override:
        root = Path(home_override).expanduser()
        return Paths(root / "config", root / "data", root / "state", root / "run")

    home = Path(env.get("HOME") or Path.home())

    def xdg(var: str, default: Path) -> Path:
        value = env.get(var)
        # XDG spec: relative paths are invalid and must be ignored.
        return Path(value) if value and Path(value).is_absolute() else default

    runtime = env.get("XDG_RUNTIME_DIR")
    runtime_dir = Path(runtime) if runtime and Path(runtime).is_absolute() else Path(f"/run/user/{os.getuid()}")
    return Paths(
        config_dir=xdg("XDG_CONFIG_HOME", home / ".config") / brand.SLUG,
        data_dir=xdg("XDG_DATA_HOME", home / ".local" / "share") / brand.SLUG,
        state_dir=xdg("XDG_STATE_HOME", home / ".local" / "state") / brand.SLUG,
        runtime_dir=runtime_dir,
    )
