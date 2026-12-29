"""``jarvis watch --for download``: L2 from the terminal (the socket command already arms it)."""

from __future__ import annotations

from typing import Any

import pytest

from linux_jarvis import cli, protocol


def test_watch_for_download_sends_the_note(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    calls: list[tuple[str, dict[str, Any]]] = []

    def fake_call(cmd: str, **args: Any) -> dict[str, Any]:
        calls.append((cmd, args))
        return {"message": "armed"}

    monkeypatch.setattr(protocol, "call", fake_call)
    assert cli.main(["watch", "--for", "download", "--note", "O PDF chegou."]) == 0
    assert calls == [("watch", {"for": "download", "note": "O PDF chegou.", "timeout": 30.0})]
    assert "armed" in capsys.readouterr().out
    assert cli.main(["watch", "1m"]) == 0
    assert calls[-1] == ("watch", {"interval": "1m", "seconds": 60.0, "timeout": 30.0})


def test_watch_needs_an_interval_or_for(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(protocol, "call", lambda *a, **k: pytest.fail("nothing to send"))
    assert cli.main(["watch"]) != 0
    assert "--for download" in capsys.readouterr().err
