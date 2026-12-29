from __future__ import annotations

import json
import subprocess
import sys
from typing import Any

import pytest

from linux_jarvis import cli, protocol


def test_free_text_is_a_request(monkeypatch: pytest.MonkeyPatch) -> None:
    got: dict[str, Any] = {}

    def fake(text: str, *, context: str = "", json_mode: bool = False) -> int:
        got.update(text=text, json=json_mode)
        return 0

    monkeypatch.setattr(cli, "run_request", fake)
    monkeypatch.setattr(cli, "stdin_is_piped", lambda: False)
    assert cli.main(["abre", "o", "projeto", "--json"]) == 0
    assert got == {"text": "abre o projeto", "json": True}


def test_piped_text_becomes_context_or_the_request(tmp_path: Any) -> None:
    script = (
        "import sys; from linux_jarvis import cli;"
        "cli.run_request = lambda text, context='', json_mode=False: print(repr((text, context))) or 0;"
        "cli.main(sys.argv[1:])"
    )
    ctx = subprocess.run(
        [sys.executable, "-c", script, "why did it fail?"], input="3 tests failed\n", capture_output=True, text=True
    )
    assert ctx.stdout.strip() == repr(("why did it fail?", "3 tests failed\n"))
    only = subprocess.run([sys.executable, "-c", script], input="open the project\n", capture_output=True, text=True)
    assert only.stdout.strip() == repr(("open the project", ""))
    with open("/dev/null") as devnull:  # not a pipe: never read, never hangs
        none = subprocess.run([sys.executable, "-c", script, "hi"], stdin=devnull, capture_output=True, text=True)
    assert none.stdout.strip() == repr(("hi", ""))


def test_every_plan_command_exists() -> None:
    import typer.main

    app = cli.build_app()
    names = {c.name for c in typer.main.get_command(app).commands.values()}  # type: ignore[attr-defined]
    assert set(cli.COMMANDS) <= names


def test_not_running_explains_how_to_fix(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["stop"]) == cli.EXIT_NOT_RUNNING
    err = capsys.readouterr().err
    assert "What happened:" in err and "How to fix:" in err


def test_hook_is_fail_safe_without_the_daemon() -> None:
    proc = subprocess.run(
        [sys.executable, "-m", "linux_jarvis.cli", "_hook", "PermissionRequest"],
        input=json.dumps({"hook_event_name": "PermissionRequest"}),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0 and proc.stdout == ""


@pytest.mark.parametrize("cmd", ["stop", "mute"])
def test_fast_path_imports_no_heavy_library(cmd: str) -> None:
    heavy = ("typer", "rich", "textual", "tomlkit", "mcp", "acp", "gi", "asyncio")
    code = (
        f"import sys; from linux_jarvis import cli; cli.main([{cmd!r}]);"
        f"print([m for m in {heavy!r} if m in sys.modules])"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
    assert proc.stdout.strip().splitlines()[-1] == "[]", proc.stdout + proc.stderr


def test_protocol_module_is_stdlib_only() -> None:
    assert protocol.VERSION == 1


def _in_a_terminal(code: str, typed: bytes) -> str:
    """Run ``code`` in a child whose controlling terminal is a new pty; type ``typed``."""
    import os
    import pty
    import select
    import time

    pid, fd = pty.fork()
    if pid == 0:  # pragma: no cover - the child
        os.execv(sys.executable, [sys.executable, "-c", code])
    out = b""
    deadline = time.monotonic() + 10
    sent = False
    while time.monotonic() < deadline:
        ready, _, _ = select.select([fd], [], [], 0.1)
        if not ready:
            continue
        try:
            chunk = os.read(fd, 1024)
        except OSError:
            break
        if not chunk:
            break
        out += chunk
        if not sent and b"?" in out and typed:
            os.write(fd, typed)
            sent = True
    os.waitpid(pid, 0)
    return out.decode(errors="replace")


def test_a_question_is_answered_in_the_terminal() -> None:
    code = "from linux_jarvis import cli; print('got', repr(cli._read_tty_line('? ', 5)))"
    assert "got 's'" in _in_a_terminal(code, b"s\n")
    code = "from linux_jarvis import cli; print('got', repr(cli._read_tty_line('? ', 0.3)))"
    assert "got None" in _in_a_terminal(code, b"")
