"""Visible terminals: tmux sessions on Jarvis's own socket (plan 2063-2067; C5).

* Each terminal is a tmux session named ``t<n>`` on ``tmux -L <brand.TMUX_SOCKET>``.
  The tmux server starts outside the service (``systemd-run --user --scope``), so a
  Jarvis restart closes nothing and a ``sudo`` the user types works (plan 2786-2791).
* The window opens in the user's default terminal, also through ``systemd-run``, and
  runs ``tmux attach``: the user sees the commands and can take the keyboard.
* States (idle, running, asking, exited) come from events, never from a polling loop:
  one tmux control-mode client per session reports when the pane's foreground command
  or its death changes (``refresh-client -B``), and its output stream starts a short
  quiet timer that checks whether the foreground program waits for typed input.
  Claude Code terminals also get their state from the hooks (claude_code.py).

The tmux 3.8 shell-integration hooks are not used: Ubuntu ships 3.6 (libraries notes 13).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import secrets
import shutil
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from linux_jarvis import brand, errors, i18n
from linux_jarvis.core.events import Event, TerminalStateChanged
from linux_jarvis.shell.api import TerminalState, TerminalView

log = logging.getLogger(__name__)

i18n.register(
    "shell.terminal",
    {
        "en": {
            "shell.tmux_missing.what": "visible terminals need tmux, and it is not installed",
            "shell.tmux_missing.fix": "Install it with: sudo apt install tmux",
            "shell.terminal_gone.what": "terminal {id} is not open",
            "shell.terminal_gone.fix": "Call terminal with action=list to see the open ones.",
            "shell.bad_id.what": "{id} is not a terminal id",
            "shell.bad_id.fix": "Use an id from terminal action=list, like t1.",
            "shell.tmux_failed.what": "tmux did not do it: {detail}",
            "shell.tmux_failed.fix": (
                "Run jarvis doctor; if it keeps failing, restart with: tmux -L {socket} kill-server"
            ),
            "shell.no_terminal_app.what": "no terminal app was found to show the terminal",
            "shell.no_terminal_app.fix": (
                "Install one (sudo apt install ptyxis), or attach by hand: tmux -L {socket} attach -t {id}"
            ),
            "shell.folder_missing.what": "the folder {path} does not exist",
            "shell.folder_missing.fix": "Check the path, or leave cwd empty to use the home folder.",
        },
        "pt": {
            "shell.tmux_missing.what": "os terminais visíveis precisam do tmux, e ele não está instalado",
            "shell.tmux_missing.fix": "Instale com: sudo apt install tmux",
            "shell.terminal_gone.what": "o terminal {id} não está aberto",
            "shell.terminal_gone.fix": "Chame terminal com action=list para ver os abertos.",
            "shell.bad_id.what": "{id} não é um id de terminal",
            "shell.bad_id.fix": "Use um id de terminal action=list, como t1.",
            "shell.tmux_failed.what": "o tmux não conseguiu: {detail}",
            "shell.tmux_failed.fix": "Rode jarvis doctor; se continuar, reinicie com: tmux -L {socket} kill-server",
            "shell.no_terminal_app.what": "nenhum app de terminal foi encontrado para mostrar o terminal",
            "shell.no_terminal_app.fix": (
                "Instale um (sudo apt install ptyxis) ou conecte à mão: tmux -L {socket} attach -t {id}"
            ),
            "shell.folder_missing.what": "a pasta {path} não existe",
            "shell.folder_missing.fix": "Confira o caminho, ou deixe cwd vazio para usar a pasta pessoal.",
        },
    },
)


def _err(code: str, **params: object) -> errors.JarvisError:
    return errors.JarvisError(
        i18n.t(f"shell.{code}.what", **params), i18n.t(f"shell.{code}.fix", **params), code=f"shell_{code}"
    )


ID_RE = re.compile(r"^t[0-9]{1,6}$")
#: Seconds of silence after output before checking whether the program waits for input.
QUIET = 1.0
#: Kernel wait channels of a process blocked reading its terminal (n_tty_read before 5.x).
TTY_WAITS = frozenset({"wait_woken", "n_tty_read"})
#: Subscription reported by the control client (at most once a second, tmux's limit).
SUB_NAME = "jstate"
SUB_FORMAT = "#{pane_current_command}|#{pane_dead}|#{pane_dead_status}|#{pane_pid}"
#: Seconds after typing a line in which the next start of a program counts as that line.
#: Later, the line already finished unseen and the program's name is used instead.
TYPED_FRESH = 5.0
#: Lines of history above the visible screen returned by ``read``.
HISTORY = 100
#: Default terminal apps, in order. Each entry: argv prefix before the command.
TERMINAL_APPS: tuple[tuple[str, ...], ...] = (
    ("xdg-terminal-exec",),
    ("ptyxis", "--new-window", "--"),
    ("gnome-terminal", "--"),
    ("kgx", "--"),
    ("x-terminal-emulator", "-e"),
)


# --------------------------------------------------------------------------- tmux


class Tmux:
    """Runs ``tmux -L <socket>`` commands without blocking the loop."""

    def __init__(self, socket: str = brand.TMUX_SOCKET, binary: str | None = None) -> None:
        self.socket = socket
        self.binary = binary or shutil.which("tmux") or "tmux"

    def argv(self, *args: str) -> list[str]:
        return [self.binary, "-L", self.socket, *args]

    def installed(self) -> bool:
        return shutil.which(self.binary) is not None or Path(self.binary).is_file()

    async def run(self, *args: str, check: bool = True, timeout: float = 5.0) -> str:
        if not self.installed():
            raise _err("tmux_missing")
        proc = await asyncio.create_subprocess_exec(
            *self.argv(*args),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout)
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            raise _err("tmux_failed", detail=f"{args[0]} took over {timeout:g} s", socket=self.socket) from None
        if check and proc.returncode != 0:
            raise _err("tmux_failed", detail=err.decode(errors="replace").strip() or args[0], socket=self.socket)
        return out.decode(errors="replace")

    async def server_running(self) -> bool:
        if not self.installed():
            return False
        try:
            await self.run("list-sessions", timeout=2.0)
        except errors.JarvisError:
            return False
        return True


# --------------------------------------------------------------------------- launchers


class Launcher(Protocol):
    async def start_server(self, argv: Sequence[str]) -> None:
        """Run the tmux command that starts the server, outside the Jarvis service."""
        ...

    async def show(self, terminal_id: str, argv: Sequence[str]) -> None:
        """Open a window of the user's terminal app running ``argv`` (tmux attach)."""
        ...


def terminal_app() -> tuple[str, ...] | None:
    for entry in TERMINAL_APPS:
        if shutil.which(entry[0]):
            return entry
    return None


async def _run(argv: Sequence[str], timeout: float = 10.0) -> tuple[int, str]:
    proc = await asyncio.create_subprocess_exec(
        *argv, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
    except TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        return -1, f"{argv[0]} took over {timeout:g} s"
    return proc.returncode or 0, out.decode(errors="replace").strip()


class SystemdLauncher:
    """``systemd-run --user``: the server in a scope, the window in a transient service.

    Both live in ``jarvis-terminal-*`` units (brand.TERMINAL_UNIT_PREFIX), outside the
    service's cgroup and limits; the socket server knows a client there is Jarvis's.
    """

    async def start_server(self, argv: Sequence[str]) -> None:
        unit = f"{brand.TERMINAL_UNIT_PREFIX}tmux-{secrets.token_hex(3)}"
        code, out = await _run(["systemd-run", "--user", "--scope", "--quiet", "--collect", f"--unit={unit}", *argv])
        if code != 0:
            raise _err("tmux_failed", detail=out or "systemd-run failed", socket=brand.TMUX_SOCKET)

    async def show(self, terminal_id: str, argv: Sequence[str]) -> None:
        app = terminal_app()
        if app is None:
            raise _err("no_terminal_app", socket=brand.TMUX_SOCKET, id=terminal_id)
        unit = f"{brand.TERMINAL_UNIT_PREFIX}{terminal_id}-{secrets.token_hex(3)}"
        code, out = await _run(["systemd-run", "--user", "--quiet", "--collect", f"--unit={unit}", *app, *argv])
        if code != 0:
            raise _err("tmux_failed", detail=out or "the terminal window did not open", socket=brand.TMUX_SOCKET)


class DryLauncher:
    """Tests and proofs: starts tmux as a plain child and never opens a window."""

    def __init__(self) -> None:
        self.shown: list[tuple[str, list[str]]] = []

    async def start_server(self, argv: Sequence[str]) -> None:
        code, out = await _run(argv)
        if code != 0:
            raise _err("tmux_failed", detail=out, socket="?")

    async def show(self, terminal_id: str, argv: Sequence[str]) -> None:
        self.shown.append((terminal_id, list(argv)))


# --------------------------------------------------------------------------- state


def parse_control_line(line: str) -> tuple[str, str]:
    """One line of tmux control mode -> (kind, data). Kinds: output, sub, exit, other."""
    if line.startswith("%output "):
        parts = line.split(" ", 2)
        return "output", parts[1] if len(parts) > 1 else ""
    if line.startswith("%extended-output "):
        return "output", line.split(" ", 2)[1]
    if line.startswith("%subscription-changed "):
        left, sep, value = line.partition(" : ")
        name = left.split(" ")[1] if " " in left else ""
        return ("sub", value) if sep and name == SUB_NAME else ("other", "")
    if line == "%exit" or line.startswith("%exit "):
        return "exit", line[6:]
    for kind in ("%begin", "%end", "%error"):
        if line.startswith(kind):
            return kind[1:], ""
    return "other", ""


@dataclass(frozen=True)
class PaneInfo:
    command: str
    dead: bool
    dead_status: int | None
    pid: int | None


def parse_pane(value: str) -> PaneInfo | None:
    parts = value.strip().split("|")
    if len(parts) != 4:
        return None
    command, dead, status, pid = parts
    return PaneInfo(
        command,
        dead == "1",
        int(status) if status.lstrip("-").isdigit() else None,
        int(pid) if pid.isdigit() else None,
    )


def foreground_pgid(shell_pid: int, proc: Path = Path("/proc")) -> int | None:
    """Foreground process group of the shell's terminal (``tpgid`` in /proc/<pid>/stat)."""
    try:
        stat = (proc / str(shell_pid) / "stat").read_text()
    except OSError:
        return None
    fields = stat.rsplit(")", 1)[-1].split()
    try:
        return int(fields[5])
    except (IndexError, ValueError):
        return None


def waits_for_input(pid: int, proc: Path = Path("/proc")) -> bool:
    """The process sleeps reading its terminal.

    shortcut: the kernel wait channel is a heuristic (wait_woken also covers some other
    waits, and programs on an event loop, like node, show ep_poll instead). Claude
    Code terminals get "asking" from its hooks; evolve with tmux 3.8 shell integration.
    """
    try:
        return (proc / str(pid) / "wchan").read_text().strip() in TTY_WAITS
    except OSError:
        return False


def decide(
    pane: PaneInfo, *, hook_state: TerminalState | None, check_input: bool, proc: Path = Path("/proc")
) -> TerminalState:
    """The state of a terminal from its pane, the hooks and (after quiet) the tty wait."""
    if pane.dead:
        return TerminalState.EXITED
    fg = foreground_pgid(pane.pid, proc) if pane.pid else None
    at_prompt = fg is None or fg <= 0 or fg == pane.pid
    if at_prompt:
        return TerminalState.IDLE
    if hook_state is not None:
        return hook_state
    if check_input and fg is not None and waits_for_input(fg, proc):
        return TerminalState.ASKING
    return TerminalState.RUNNING


@dataclass
class Terminal:
    id: str
    cwd: str
    title: str = ""
    state: TerminalState = TerminalState.IDLE
    pane: PaneInfo | None = None
    exit_code: int | None = None
    claude: bool = False  # Claude Code runs in it (hooks drive part of the state)
    hook_state: TerminalState | None = None
    last_hook: str = ""
    typed: str = ""  # the last line Jarvis typed, until a program starts
    typed_at: float = 0.0
    running: str = ""  # what started when the terminal left idle; sent when it finishes
    watcher: asyncio.Task[None] | None = None
    client: asyncio.subprocess.Process | None = None
    quiet: asyncio.TimerHandle | None = None


# --------------------------------------------------------------------------- manager


class TerminalManager:
    def __init__(
        self,
        tmux: Tmux,
        launcher: Launcher,
        post: Callable[[Event], None],
        *,
        env: Mapping[str, str] | None = None,
        proc: Path = Path("/proc"),
    ) -> None:
        self.tmux = tmux
        self.launcher = launcher
        self.post = post
        self.env = dict(env or {})
        self.proc = proc
        self.terminals: dict[str, Terminal] = {}
        self.on_change: list[Callable[[Terminal, TerminalState], None]] = []

    # ---- lifecycle

    async def start(self) -> None:
        """Pick up the sessions that survived a restart (plan 2065)."""
        if not await self.tmux.server_running():
            return
        out = await self.tmux.run("list-panes", "-a", "-F", "#{session_name}\t#{pane_current_path}", check=False)
        for line in out.splitlines():
            name, _, cwd = line.partition("\t")
            if ID_RE.match(name) and name not in self.terminals:
                term = Terminal(name, cwd)
                self.terminals[name] = term
                await self._refresh(term)
                self._watch(term)

    async def stop(self) -> None:
        """Stop watching. The sessions keep running."""
        for term in self.terminals.values():
            await self._unwatch(term)

    # ---- actions

    async def open(self, command: str | None, cwd: str, *, claude: bool = False) -> TerminalView:
        if not os.path.isdir(cwd):  # noqa: ASYNC240 - one stat
            raise _err("folder_missing", path=cwd)
        tid = await self._next_id()
        args = ["new-session", "-d", "-s", tid, "-c", cwd, "-x", "200", "-y", "50"]
        for key, value in {brand.env("TERMINAL_ID"): tid, **self.env}.items():
            args += ["-e", f"{key}={value}"]
        if await self.tmux.server_running():
            await self.tmux.run(*args)
        else:
            if not self.tmux.installed():
                raise _err("tmux_missing")
            await self.launcher.start_server(self.tmux.argv(*args))
        term = Terminal(tid, cwd, title=(command or "")[:80], claude=claude)
        if claude:
            term.hook_state = TerminalState.RUNNING
        self.terminals[tid] = term
        await self._refresh(term)
        self._watch(term)
        if command:
            await self._type(tid, command)
        await self.launcher.show(tid, self.tmux.argv("attach-session", "-t", f"={tid}"))
        return await self.read(tid)

    async def send(self, tid: str, command: str) -> TerminalView:
        await self._existing(tid)
        await self._type(tid, command)
        return await self.read(tid)

    async def read(self, tid: str) -> TerminalView:
        term = await self._existing(tid)
        screen = await self.tmux.run("capture-pane", "-p", "-J", "-t", tid, "-S", f"-{HISTORY}")
        return TerminalView(tid, term.state, screen.rstrip("\n"), title=term.title, cwd=term.cwd)

    async def close(self, tid: str) -> TerminalView:
        term = await self._existing(tid)
        screen = await self.tmux.run("capture-pane", "-p", "-J", "-t", tid, check=False)
        await self.tmux.run("kill-session", "-t", f"={tid}", check=False)
        await self._unwatch(term)
        self._set(term, TerminalState.EXITED)
        self.terminals.pop(tid, None)
        return TerminalView(tid, TerminalState.EXITED, screen.rstrip("\n"), title=term.title, cwd=term.cwd)

    async def list(self) -> list[TerminalView]:
        return [TerminalView(t.id, t.state, "", title=t.title, cwd=t.cwd) for t in self.terminals.values()]

    def hook(self, tid: str | None, state: TerminalState | None, hook: str) -> None:
        """A Claude Code hook changed what the terminal is doing."""
        term = self.terminals.get(tid or "")
        if term is None:
            return
        term.claude = True
        term.hook_state = state
        term.last_hook = hook
        if term.pane is not None:
            self._set(term, decide(term.pane, hook_state=state, check_input=False, proc=self.proc))

    # ---- internals

    def _check_id(self, tid: str) -> None:
        if not ID_RE.match(tid):
            raise _err("bad_id", id=tid)

    async def _existing(self, tid: str) -> Terminal:
        self._check_id(tid)
        term = self.terminals.get(tid)
        if term is None or term.state == TerminalState.EXITED:
            raise _err("terminal_gone", id=tid)
        return term

    async def _next_id(self) -> str:
        used = set(self.terminals)
        if await self.tmux.server_running():
            out = await self.tmux.run("list-sessions", "-F", "#{session_name}", check=False)
            used |= {s for s in out.split() if ID_RE.match(s)}
        n = max((int(s[1:]) for s in used), default=0) + 1
        return f"t{n}"

    async def _type(self, tid: str, command: str) -> None:
        term = self.terminals.get(tid)
        if term is not None:
            term.typed, term.typed_at = command, time.monotonic()
        await self.tmux.run("send-keys", "-t", tid, "-l", "--", command)
        await self.tmux.run("send-keys", "-t", tid, "Enter")

    async def _refresh(self, term: Terminal) -> None:
        out = await self.tmux.run("display-message", "-p", "-t", term.id, SUB_FORMAT, check=False)
        pane = parse_pane(out)
        if pane is not None:
            self._update(term, pane, check_input=False)

    def _update(self, term: Terminal, pane: PaneInfo, *, check_input: bool) -> None:
        term.pane = pane
        fg = foreground_pgid(pane.pid, self.proc) if pane.pid else None
        if term.hook_state is not None and (fg is None or fg == pane.pid):
            term.hook_state = None  # Claude Code exited: the hooks no longer speak for it
        if pane.dead:
            term.exit_code = pane.dead_status
        self._set(term, decide(pane, hook_state=term.hook_state, check_input=check_input, proc=self.proc))

    def _set(self, term: Terminal, state: TerminalState) -> None:
        previous = term.state
        if state == previous:
            return
        term.state = state
        busy = (TerminalState.RUNNING, TerminalState.ASKING)
        if previous == TerminalState.IDLE and state in busy:
            # shortcut: the line Jarvis typed, else the foreground program's name (what the
            # user typed is not known). Evolve with tmux 3.8 shell integration (command marks).
            fresh = term.typed and time.monotonic() - term.typed_at <= TYPED_FRESH
            term.running = term.typed if fresh else (term.pane.command if term.pane else "")
            term.typed = ""
        finished = previous in busy and state in (TerminalState.IDLE, TerminalState.EXITED)
        self.post(
            TerminalStateChanged(
                terminal_id=term.id,
                state=state.value,
                previous=previous.value,
                exit_code=term.exit_code if state == TerminalState.EXITED else None,
                command=term.running if finished else "",
            )
        )
        if finished:
            term.running = ""
        for cb in self.on_change:
            try:
                cb(term, previous)
            except Exception:
                log.exception("terminal listener failed")

    def _watch(self, term: Terminal) -> None:
        if term.watcher is None or term.watcher.done():
            term.watcher = asyncio.ensure_future(self._control(term))

    async def _unwatch(self, term: Terminal) -> None:
        if term.quiet is not None:
            term.quiet.cancel()
        if term.client is not None and term.client.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                term.client.terminate()
        if term.watcher is not None:
            term.watcher.cancel()
            await asyncio.gather(term.watcher, return_exceptions=True)

    async def _control(self, term: Terminal) -> None:
        """Read one control-mode client until the session ends."""
        try:
            client = await asyncio.create_subprocess_exec(
                *self.tmux.argv("-C", "attach-session", "-t", f"={term.id}"),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
        except OSError:
            log.warning("terminal %s: control client did not start", term.id)
            return
        term.client = client
        assert client.stdin is not None and client.stdout is not None
        client.stdin.write(f"refresh-client -B '{SUB_NAME}:%*:{SUB_FORMAT}'\n".encode())
        with contextlib.suppress(ConnectionError):
            await client.stdin.drain()
        loop = asyncio.get_running_loop()
        try:
            while line := await client.stdout.readline():
                self.feed(term, line.decode(errors="replace").rstrip("\r\n"), loop)
        finally:
            if client.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    client.terminate()
            await client.wait()
        if term.id in self.terminals and term.state != TerminalState.EXITED:
            # The client ended without being stopped: the session is gone.
            self._set(term, TerminalState.EXITED)

    def feed(self, term: Terminal, line: str, loop: asyncio.AbstractEventLoop) -> None:
        """Handle one control-mode line (separate for tests)."""
        kind, data = parse_control_line(line)
        if kind == "sub":
            pane = parse_pane(data)
            if pane is not None:
                self._update(term, pane, check_input=False)
        elif kind == "output":
            if term.state == TerminalState.ASKING and term.hook_state is None:
                self._set(term, TerminalState.RUNNING)
            if term.quiet is not None:
                term.quiet.cancel()
            term.quiet = loop.call_later(QUIET, self._quiet, term)
        elif kind == "exit":
            self._set(term, TerminalState.EXITED)

    def _quiet(self, term: Terminal) -> None:
        term.quiet = None
        if term.pane is not None and term.state != TerminalState.EXITED:
            self._update(term, term.pane, check_input=True)


def default_cwd(cwd: str | None) -> str:
    if not cwd:
        return str(Path.home())
    return os.path.expanduser(cwd)
