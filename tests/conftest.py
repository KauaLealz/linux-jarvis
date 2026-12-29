"""Every test runs in an isolated JARVIS_HOME: no test touches the user's real config,
data, socket or desktop session."""

from __future__ import annotations

import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest

from linux_jarvis import i18n, paths


@pytest.fixture(autouse=True)
def jarvis_home(monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    # Short path under /tmp: Unix socket paths are limited to 107 bytes.
    with tempfile.TemporaryDirectory(prefix="jh-", dir="/tmp") as tmp:
        monkeypatch.setenv("JARVIS_HOME", tmp)
        for var in ("NOTIFY_SOCKET", "WATCHDOG_USEC", "WATCHDOG_PID", "JARVIS_SUBSYSTEMS"):
            monkeypatch.delenv(var, raising=False)
        i18n.set_language("en")
        yield Path(tmp)
    i18n.set_language("en")


@pytest.fixture
def jpaths(jarvis_home: Path) -> paths.Paths:
    return paths.resolve().ensure()
