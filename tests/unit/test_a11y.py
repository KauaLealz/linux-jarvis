"""The accessibility bus check that keeps libatspi from aborting the daemon."""

from __future__ import annotations

import socket
from pathlib import Path

import pytest

from linux_jarvis import a11y
from linux_jarvis.watch import sources


def test_a_listening_socket_is_reachable_and_a_removed_one_is_not(tmp_path: Path) -> None:
    path = tmp_path / "bus_0"
    srv = socket.socket(socket.AF_UNIX)
    srv.bind(str(path))
    srv.listen(1)
    try:
        assert a11y.address_reachable(f"unix:path={path},guid=1")
        # the real session's case: org.a11y.Bus still names a socket file that is gone
        assert not a11y.address_reachable(f"unix:path={tmp_path / 'bus'},guid=1")
        assert a11y.address_reachable(f"unix:path={tmp_path / 'bus'};unix:path={path}")
        assert not a11y.address_reachable("tcp:host=localhost,port=1")
    finally:
        srv.close()


def test_typing_listener_does_not_start_atspi_without_the_bus(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(a11y, "reachable_sync", lambda: False)
    listener = sources.TypingListener(lambda: None)
    listener.start_in_glib()
    assert not listener.available
    assert listener._listener is None  # Atspi.init never ran
    assert "unreachable" in listener.error
