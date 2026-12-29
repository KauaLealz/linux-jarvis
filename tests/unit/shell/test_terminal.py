"""Terminals: control-mode parsing, state decisions and the manager with a fake tmux (C5)."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from pathlib import Path

import pytest

from linux_jarvis import errors
from linux_jarvis.core.events import Event, TerminalStateChanged
from linux_jarvis.shell.api import TerminalState
from linux_jarvis.shell.terminal import (
    SUB_NAME,
    DryLauncher,
    PaneInfo,
    TerminalManager,
    Tmux,
    decide,
    parse_control_line,
    parse_pane,
)


def test_parse_control_lines() -> None:
    assert parse_control_line("%output %1 hello\\015\\012") == ("output", "%1")
    assert parse_control_line(f"%subscription-changed {SUB_NAME} $1 @1 0 %1 : bash|0||4242") == ("sub", "bash|0||4242")
    assert parse_control_line("%subscription-changed other $1 @1 0 %1 : x") == ("other", "")
    assert parse_control_line("%exit") == ("exit", "")
    assert parse_control_line("%exit server exited") == ("exit", "server exited")
    assert parse_control_line("%begin 1 2 0")[0] == "begin"
    assert parse_pane("bash|0||4242") == PaneInfo("bash", False, None, 4242)
    assert parse_pane("bash|1|3|4242") == PaneInfo("bash", True, 3, 4242)
    assert parse_pane("garbage") is None


def fake_proc(root: Path, pid: int, tpgid: int, wchans: dict[int, str]) -> Path:
    (root / str(pid)).mkdir(parents=True, exist_ok=True)
    (root / str(pid) / "stat").write_text(f"{pid} (bash) S 1 {pid} {pid} 34816 {tpgid} 4194560 0 0")
    for p, w in wchans.items():
        (root / str(p)).mkdir(parents=True, exist_ok=True)
        (root / str(p) / "wchan").write_text(w)
    return root


def test_decide_states(tmp_path: Path) -> None:
    shell = PaneInfo("bash", False, None, 100)
    proc = fake_proc(tmp_path / "a", 100, 100, {})
    assert decide(shell, hook_state=None, check_input=True, proc=proc) == TerminalState.IDLE
    proc = fake_proc(tmp_path / "b", 100, 200, {200: "hrtimer_nanosleep"})
    assert decide(shell, hook_state=None, check_input=True, proc=proc) == TerminalState.RUNNING
    proc = fake_proc(tmp_path / "c", 100, 200, {200: "wait_woken"})
    assert decide(shell, hook_state=None, check_input=False, proc=proc) == TerminalState.RUNNING
    assert decide(shell, hook_state=None, check_input=True, proc=proc) == TerminalState.ASKING
    assert decide(shell, hook_state=TerminalState.IDLE, check_input=True, proc=proc) == TerminalState.IDLE
    assert decide(PaneInfo("bash", True, 0, 100), hook_state=None, check_input=False, proc=proc) == TerminalState.EXITED


class FakeTmux(Tmux):
    def __init__(self) -> None:
        super().__init__("jarvis-test", binary="/bin/true")
        self.calls: list[tuple[str, ...]] = []
        self.running = False
        self.pane = "bash|0||100"

    def installed(self) -> bool:
        return True

    async def run(self, *args: str, check: bool = True, timeout: float = 5.0) -> str:
        self.calls.append(args)
        if args[0] == "list-sessions":
            if not self.running:
                raise errors.JarvisError("no server", "x")
            return "t1\nt2\nother\n"
        if args[0] == "display-message":
            return self.pane + "\n"
        if args[0] == "capture-pane":
            return "$ make test\nok\n"
        if args[0] == "list-panes":
            return "t1\t/home/x\n"
        return ""


class RecordingLauncher(DryLauncher):
    def __init__(self) -> None:
        super().__init__()
        self.servers: list[list[str]] = []

    async def start_server(self, argv: Sequence[str]) -> None:
        self.servers.append(list(argv))


@pytest.fixture
def setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    tmux = FakeTmux()
    launcher = RecordingLauncher()
    events: list[Event] = []
    proc = fake_proc(tmp_path / "proc", 100, 100, {})
    mgr = TerminalManager(tmux, launcher, events.append, env={"JARVIS_HOME": "/tmp/jh"}, proc=proc)
    monkeypatch.setattr(mgr, "_watch", lambda term: None)  # no control client in unit tests
    return mgr, tmux, launcher, events, proc


async def test_open_starts_the_server_outside_and_shows_a_window(setup, tmp_path: Path) -> None:
    mgr, tmux, launcher, _, _ = setup
    view = await mgr.open("make test", str(tmp_path))
    assert view.id == "t1" and view.state == TerminalState.IDLE and "make test" in view.screen
    (server,) = launcher.servers
    assert server[:4] == ["/bin/true", "-L", "jarvis-test", "new-session"]
    assert "JARVIS_TERMINAL_ID=t1" in server and "JARVIS_HOME=/tmp/jh" in server
    assert ("send-keys", "-t", "t1", "-l", "--", "make test") in tmux.calls
    assert ("send-keys", "-t", "t1", "Enter") in tmux.calls
    assert launcher.shown == [("t1", ["/bin/true", "-L", "jarvis-test", "attach-session", "-t", "=t1"])]


async def test_next_id_skips_ids_in_use(setup, tmp_path: Path) -> None:
    mgr, tmux, launcher, _, _ = setup
    tmux.running = True
    view = await mgr.open(None, str(tmp_path))
    assert view.id == "t3" and not launcher.servers  # server already up: plain tmux call
    assert any(c[0] == "new-session" for c in tmux.calls)


async def test_state_events_from_control_lines(setup, tmp_path: Path) -> None:
    mgr, _, _, events, proc = setup
    await mgr.open(None, str(tmp_path))
    term = mgr.terminals["t1"]
    loop = asyncio.get_running_loop()
    fake_proc(proc, 100, 300, {300: "hrtimer_nanosleep"})
    mgr.feed(term, f"%subscription-changed {SUB_NAME} $1 @1 0 %1 : sleep|0||100", loop)
    assert term.state == TerminalState.RUNNING
    fake_proc(proc, 100, 300, {300: "wait_woken"})
    mgr.feed(term, "%output %1 Continue? [y/N]", loop)
    mgr._quiet(term)  # what the quiet timer runs after QUIET seconds
    assert term.state == TerminalState.ASKING
    mgr.feed(term, "%output %1 y", loop)
    assert term.state == TerminalState.RUNNING
    fake_proc(proc, 100, 100, {})
    mgr.feed(term, f"%subscription-changed {SUB_NAME} $1 @1 0 %1 : bash|0||100", loop)
    mgr.feed(term, "%exit", loop)
    states = [(e.previous, e.state) for e in events if isinstance(e, TerminalStateChanged)]
    assert states == [
        ("idle", "running"),
        ("running", "asking"),
        ("asking", "running"),
        ("running", "idle"),
        ("idle", "exited"),
    ]
    if term.quiet is not None:
        term.quiet.cancel()


async def test_finished_events_name_the_command(setup, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """watch request 3: the line Jarvis typed, else the program's name; only when it finishes."""
    mgr, _, _, events, proc = setup
    await mgr.open("make test", str(tmp_path))
    term = mgr.terminals["t1"]
    loop = asyncio.get_running_loop()

    def pane(command: str, fg: int) -> None:
        fake_proc(proc, 100, fg, {fg: "hrtimer_nanosleep"} if fg != 100 else {})
        mgr.feed(term, f"%subscription-changed {SUB_NAME} $1 @1 0 %1 : {command}|0||100", loop)

    pane("make", 300)
    pane("bash", 100)
    # The user typed this one: only the program's name is known.
    pane("sleep", 301)
    pane("bash", 100)
    # Jarvis typed it long ago (it finished unseen): the name, not the stale line.
    await mgr.send("t1", "ls")
    monkeypatch.setattr(term, "typed_at", term.typed_at - 60)
    pane("vim", 302)
    await mgr.close("t1")
    got = [(e.previous, e.state, e.command) for e in events if isinstance(e, TerminalStateChanged)]
    assert got == [
        ("idle", "running", ""),
        ("running", "idle", "make test"),
        ("idle", "running", ""),
        ("running", "idle", "sleep"),
        ("idle", "running", ""),
        ("running", "exited", "vim"),
    ]


async def test_hooks_drive_claude_terminals(setup, tmp_path: Path) -> None:
    mgr, _, _, _, proc = setup
    await mgr.open(None, str(tmp_path), claude=True)
    term = mgr.terminals["t1"]
    fake_proc(proc, 100, 500, {500: "ep_poll"})  # claude (node) in the foreground
    mgr.feed(term, f"%subscription-changed {SUB_NAME} $1 @1 0 %1 : claude|0||100", asyncio.get_running_loop())
    assert term.state == TerminalState.RUNNING
    mgr.hook("t1", TerminalState.ASKING, "PermissionRequest")
    assert term.state == TerminalState.ASKING
    mgr.hook("t1", TerminalState.IDLE, "Stop")
    assert term.state == TerminalState.IDLE and term.last_hook == "Stop"


async def test_read_send_close_and_errors(setup, tmp_path: Path) -> None:
    mgr, tmux, _, _, _ = setup
    with pytest.raises(errors.JarvisError) as exc:
        await mgr.read("t9")
    assert exc.value.code == "shell_terminal_gone" and exc.value.fix
    with pytest.raises(errors.JarvisError) as exc:
        await mgr.read("t1; kill-server")
    assert exc.value.code == "shell_bad_id"
    with pytest.raises(errors.JarvisError) as exc:
        await mgr.open(None, str(tmp_path / "nope"))
    assert exc.value.code == "shell_folder_missing"
    await mgr.open(None, str(tmp_path))
    await mgr.send("t1", "ls")
    assert ("send-keys", "-t", "t1", "-l", "--", "ls") in tmux.calls
    closed = await mgr.close("t1")
    assert closed.state == TerminalState.EXITED and ("kill-session", "-t", "=t1") in tmux.calls
    assert await mgr.list() == []


async def test_tmux_missing_has_a_fix(tmp_path: Path) -> None:
    mgr = TerminalManager(Tmux("x", binary="/nonexistent/tmux"), DryLauncher(), lambda e: None)
    with pytest.raises(errors.JarvisError) as exc:
        await mgr.open(None, str(tmp_path))
    assert exc.value.code == "shell_tmux_missing" and "apt install tmux" in exc.value.fix
