"""The setup subsystem: ``setup`` and ``doctor_report`` over the socket, and the analysis
that runs again by itself after an Ubuntu update."""

from __future__ import annotations

import getpass
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from linux_jarvis import protocol
from linux_jarvis.paths import Paths
from linux_jarvis.setup import analysis, service
from linux_jarvis.subsystem import DaemonContext
from tests.unit.setup.test_analysis import fake_gio
from tests.unit.setup.test_screens import Policy, running  # noqa: F401 - fixture


def test_setup_command_caches_the_analysis(running: Policy, jpaths: Paths) -> None:  # noqa: F811
    reply = protocol.call("setup", timeout=10.0, refresh=True)
    assert reply["analysis"]["seconds"] < analysis.TIME_BUDGET
    cached = service.load_cached(jpaths.state_dir)
    assert cached is not None and cached["fingerprint"] == reply["analysis"]["fingerprint"]
    assert (jpaths.state_dir / "analysis.json").stat().st_mode & 0o777 == 0o600
    again = protocol.call("setup", timeout=10.0, refresh=False)
    assert again["analysis"]["at"] == reply["analysis"]["at"]


def test_doctor_lists_setup_checks_and_the_report_has_no_personal_data(running: Policy, jpaths: Paths) -> None:  # noqa: F811
    checks = protocol.call("doctor", timeout=30.0)["checks"]
    names = {c["name"] for c in checks if c["subsystem"] == "setup"}
    assert {"Ubuntu, GNOME and Wayland", "App reading (accessibility)", "Window Calls extension",
            "Voice models", "Start at login"} <= names  # fmt: skip
    path = Path(protocol.call("doctor_report", timeout=30.0)["path"])
    assert path.parent == jpaths.state_dir
    text = path.read_text()
    assert "## checks" in text and "setup:" in text
    assert str(Path.home()) not in text and getpass.getuser() not in text


async def test_analysis_runs_again_after_an_ubuntu_update(jpaths: Paths, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(analysis, "collect_gio", fake_gio)
    sub = service.SetupSubsystem()
    sub.ctx = cast(DaemonContext, SimpleNamespace(paths=jpaths, glib=SimpleNamespace(running=False)))
    await sub.recheck_after_update()
    assert service.load_cached(jpaths.state_dir) is None  # never analysed: the first run does it

    old: dict[str, Any] = {"version": analysis.SCHEMA_VERSION, "fingerprint": "24.04|6.8.0|1", "apps": []}
    service.save_cached(jpaths.state_dir, old)
    await sub.recheck_after_update()
    fresh = service.load_cached(jpaths.state_dir)
    assert fresh is not None and fresh["fingerprint"] == analysis.fingerprint()
    assert len(fresh["apps"]) == 4

    at = fresh["at"]
    await sub.recheck_after_update()  # same system: nothing to do
    assert json.loads((jpaths.state_dir / "analysis.json").read_text())["at"] == at
