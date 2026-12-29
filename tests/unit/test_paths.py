from __future__ import annotations

import os
import stat
from pathlib import Path

from linux_jarvis import paths


def test_xdg_defaults_match_the_plan() -> None:
    p = paths.resolve({"HOME": "/home/ana", "XDG_RUNTIME_DIR": "/run/user/1000"})
    assert p.config_dir == Path("/home/ana/.config/jarvis")
    assert p.data_dir == Path("/home/ana/.local/share/jarvis")
    assert p.state_dir == Path("/home/ana/.local/state/jarvis")
    assert p.socket == Path("/run/user/1000/jarvis.sock")
    assert p.config_file.name == "config.toml" and p.apps_file.name == "apps.toml"
    assert p.mcp_file.name == "mcp.json" and p.rules_file.name == "rules.md" and p.rules_dir.name == "rules"
    assert p.memory_dir == p.data_dir / "memory"
    assert p.db_file == p.data_dir / "jarvis.db" and p.schedule_db == p.data_dir / "schedule.db"
    assert p.models_dir == p.data_dir / "models"
    assert p.outputs_dir.parent == p.state_dir and p.undo_dir.parent == p.state_dir


def test_xdg_variables_override_and_relative_ones_are_ignored() -> None:
    env = {"HOME": "/h", "XDG_CONFIG_HOME": "/c", "XDG_DATA_HOME": "relative", "XDG_STATE_HOME": "/s"}
    p = paths.resolve(env)
    assert p.config_dir == Path("/c/jarvis")
    assert p.data_dir == Path("/h/.local/share/jarvis")
    assert p.state_dir == Path("/s/jarvis")
    assert p.runtime_dir == Path(f"/run/user/{os.getuid()}")


def test_jarvis_home_puts_everything_in_one_place(tmp_path: Path) -> None:
    p = paths.resolve({"JARVIS_HOME": str(tmp_path), "HOME": "/nope"})
    assert {p.config_dir, p.data_dir, p.state_dir, p.runtime_dir} == {
        tmp_path / "config",
        tmp_path / "data",
        tmp_path / "state",
        tmp_path / "run",
    }


def test_ensure_creates_private_directories(tmp_path: Path) -> None:
    p = paths.resolve({"JARVIS_HOME": str(tmp_path / "x")}).ensure()
    for d in (p.config_dir, p.data_dir, p.state_dir, p.runtime_dir, p.memory_dir, p.outputs_dir):
        assert d.is_dir()
        assert stat.S_IMODE(d.stat().st_mode) == 0o700


def test_tests_never_see_the_real_home(jarvis_home: Path) -> None:
    assert paths.resolve().config_dir == jarvis_home / "config"
