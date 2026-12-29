"""jarvis update: show what changes, install next to the current one, switch, roll back in 30 s."""

from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from linux_jarvis import errors
from linux_jarvis.setup import update


def git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True)


def make_release_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "upstream"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.email", "t@example.invalid")
    git(repo, "config", "user.name", "t")
    (repo / "pyproject.toml").write_text('dependencies = [\n    "rich==15.0.0",\n]\n')
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "feat: first")
    git(repo, "tag", "v0.1.0")
    (repo / "pyproject.toml").write_text('dependencies = [\n    "rich==15.1.0",\n]\n')
    (repo / "NEWS").write_text("faster\n")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "feat: faster status")
    git(repo, "tag", "v0.2.0")
    return repo


def installed(tmp_path: Path, repo: Path) -> update.Layout:
    layout = update.Layout(tmp_path / "root")
    (layout.versions / "0.1.0/venv/bin").mkdir(parents=True)
    layout.root.mkdir(exist_ok=True)
    subprocess.run(["git", "clone", "-q", str(repo), str(layout.src)], check=True)
    git(layout.src, "tag", "-d", "v0.2.0")  # the clone only knew the old release
    layout.switch(layout.version_dir("0.1.0") / "venv")
    layout.save_info({"version": "0.1.0", "source": str(repo)})
    return layout


class FakeHost(update.Host):
    def __init__(self, *, new_starts: bool = True, answer: bool | None = True, built: str | None = None) -> None:
        self.built = built  # what the new venv's metadata says; None = the version of its folder
        self.stops = 0
        self.on_restart: list[Any] = []
        self.ran: list[list[str]] = []
        self.said: list[str] = []
        self.restarts = 0
        self.running = "0.1.0"
        self.new_starts = new_starts
        self.answer = answer
        self.clock = 0.0
        self.layout: update.Layout | None = None
        super().__init__(
            run=self._run, restart=self._restart, stop=self._stop, alive_version=lambda: self.running,
            ask=lambda _p: self.answer,
            say=self.said.append, sleep=self._sleep, monotonic=lambda: self.clock,
        )  # fmt: skip

    def _run(self, cmd: Sequence[str], env: dict[str, str] | None = None, cwd: Path | None = None) -> tuple[int, str]:
        self.ran.append(list(cmd))
        if cmd[0] == "git":
            out = subprocess.run(list(cmd), capture_output=True, text=True, check=False)
            return out.returncode, out.stdout + out.stderr
        if cmd[:2] == ["uv", "venv"]:
            Path(cmd[-1], "bin").mkdir(parents=True, exist_ok=True)
        if cmd[-1].startswith("import importlib.metadata"):
            return 0, self.built or Path(cmd[0]).parents[2].name + "\n"
        return 0, ""

    def _stop(self) -> None:
        self.stops += 1
        self.running = "stopped"

    def _restart(self) -> None:
        self.restarts += 1
        assert self.layout is not None
        target = self.layout.current_target()
        version = target.parent.name if target else "?"
        self.running = version if (version == "0.1.0" or self.new_starts) else "dead"
        for hook in self.on_restart:
            hook(version)

    def _sleep(self, seconds: float) -> None:
        self.clock += seconds


def test_update_shows_changes_installs_side_by_side_and_switches(tmp_path: Path) -> None:
    layout = installed(tmp_path, make_release_repo(tmp_path))
    host = FakeHost()
    host.layout = layout
    assert update.Updater(layout, host).update() == 0
    assert "New version: 0.1.0 → 0.2.0" in host.said
    assert any("feat: faster status" in line for line in host.said)
    assert any('"rich==15.1.0"' in line for line in host.said)
    assert layout.current_target() == layout.version_dir("0.2.0") / "venv"
    assert (layout.version_dir("0.2.0") / "src/NEWS").read_text() == "faster\n"
    assert json.loads(layout.info_file.read_text())["version"] == "0.2.0"
    assert (layout.version_dir("0.1.0")).exists()  # kept for a manual rollback
    sync = next(c for c in host.ran if c[:2] == ["uv", "sync"])
    assert "--frozen" in sync and "--no-dev" in sync
    assert host.said[-1] == "Updated to 0.2.0."


def test_rolls_back_when_the_new_version_does_not_answer_in_30_s(tmp_path: Path) -> None:
    layout = installed(tmp_path, make_release_repo(tmp_path))
    host = FakeHost(new_starts=False)
    host.layout = layout
    with pytest.raises(errors.JarvisError) as exc:
        update.Updater(layout, host).update()
    assert exc.value.code == "rolled_back"
    assert "did not start within 30 s" in exc.value.what and "journalctl" in exc.value.fix
    assert layout.current_target() == layout.version_dir("0.1.0") / "venv"
    assert host.running == "0.1.0" and host.restarts == 2
    assert host.clock >= update.START_TIMEOUT
    assert not layout.version_dir("0.2.0").exists()
    assert json.loads(layout.info_file.read_text())["version"] == "0.1.0"


def test_failed_install_changes_nothing(tmp_path: Path) -> None:
    layout = installed(tmp_path, make_release_repo(tmp_path))
    host = FakeHost()
    host.layout = layout
    original = host._run

    def failing(cmd: Sequence[str], env: Any = None, cwd: Any = None) -> tuple[int, str]:
        if cmd[:2] == ["uv", "sync"]:
            return 1, "error: network unreachable"
        return original(cmd, env, cwd)

    host.run = failing
    with pytest.raises(errors.JarvisError) as exc:
        update.Updater(layout, host).update()
    assert exc.value.code == "install_failed" and "network unreachable" in exc.value.what
    assert layout.current_target() == layout.version_dir("0.1.0") / "venv"
    assert host.restarts == 0


def test_already_newest_and_no_answer(tmp_path: Path) -> None:
    layout = installed(tmp_path, make_release_repo(tmp_path))
    host = FakeHost(answer=False)
    host.layout = layout
    assert update.Updater(layout, host).update() == 1
    assert host.said[-1] == "Not updated." and host.restarts == 0
    host = FakeHost(answer=None)
    host.layout = layout
    with pytest.raises(errors.JarvisError) as exc:
        update.Updater(layout, host).update()
    assert exc.value.code == "no_tty"
    layout.save_info({"version": "0.2.0"})
    host = FakeHost()
    host.layout = layout
    assert update.Updater(layout, host).update() == 0
    assert host.said == ["You already have the newest version (0.2.0)."]


def test_not_installed_says_how(tmp_path: Path) -> None:
    with pytest.raises(errors.JarvisError) as exc:
        update.Updater(update.Layout(tmp_path / "none"), FakeHost()).check()
    assert exc.value.code == "not_installed" and "install.sh" in exc.value.fix


def test_a_tag_whose_package_says_another_version_is_refused_before_switching(tmp_path: Path) -> None:
    layout = installed(tmp_path, make_release_repo(tmp_path))
    host = FakeHost(built="0.2.0.dev0")
    host.layout = layout
    with pytest.raises(errors.JarvisError) as exc:
        update.Updater(layout, host).update()
    assert exc.value.code == "install_failed"
    assert "v0.2.0 says it is version 0.2.0.dev0" in exc.value.what
    assert layout.current_target() == layout.version_dir("0.1.0") / "venv" and host.restarts == 0


def test_versions_compare_as_pep_440(tmp_path: Path) -> None:
    """install.sh writes pyproject's 0.1.0.dev0; the v0.1.0 release is newer than that."""
    layout = installed(tmp_path, make_release_repo(tmp_path))
    layout.save_info({"version": "0.1.0.dev0"})
    host = FakeHost()
    host.layout = layout
    git(layout.src, "tag", "v0.3.0rc1")  # pre-releases are not offered
    plan = update.Updater(layout, host).check()
    assert plan is not None and (plan.new, plan.tag) == ("0.2.0", "v0.2.0")
    assert update.same_version("0.2", "0.2.0") and not update.same_version("dead", "0.2.0")


def test_rollback_puts_back_the_database_copy_the_migration_made(tmp_path: Path) -> None:
    layout = installed(tmp_path, make_release_repo(tmp_path))
    db = tmp_path / "data/jarvis.db"
    db.parent.mkdir()
    db.write_text("schema 1")
    old_copy = db.with_name("jarvis.db.v1-20200101-000000.bak")
    old_copy.write_text("an older update's copy")
    os.utime(old_copy, (1, 1))
    host = FakeHost(new_starts=False)
    host.layout = layout

    def migrate(version: str) -> None:  # what memory/db.py does when the new version starts
        if version == "0.2.0":
            db.with_name("jarvis.db.v1-20990101-000000.bak").write_text("schema 1")
            db.write_text("schema 2")
            db.with_name("jarvis.db-wal").write_text("wal of schema 2")

    host.on_restart.append(migrate)
    with pytest.raises(errors.JarvisError) as exc:
        update.Updater(layout, host, db_file=db).update()
    assert "The database went back to the copy made before 0.2.0 changed it." in exc.value.what
    assert db.read_text() == "schema 1" and not db.with_name("jarvis.db-wal").exists()
    assert [p.read_text() for p in db.parent.glob("jarvis.db.from-0.2.0-*.bak")] == ["schema 2"]
    assert host.stops == 1 and host.running == "0.1.0"


def test_rollback_without_a_migration_leaves_the_database(tmp_path: Path) -> None:
    layout = installed(tmp_path, make_release_repo(tmp_path))
    db = tmp_path / "jarvis.db"
    db.write_text("schema 1")
    host = FakeHost(new_starts=False)
    host.layout = layout
    with pytest.raises(errors.JarvisError) as exc:
        update.Updater(layout, host, db_file=db).update()
    assert "database" not in exc.value.what and db.read_text() == "schema 1"
