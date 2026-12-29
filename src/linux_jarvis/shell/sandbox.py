"""Where ``run`` commands execute (plan 2021-2061).

* Read box (``changes`` false): bwrap with the whole system read-only, no network,
  no other processes, ``/run`` hidden (so no D-Bus or other sockets) and the secret
  folders replaced by empty ones. Exactly plan 2025-2029, plus more secret paths.
* Outside the box: the fixed list of system queries (``commands.SYSTEM_QUERIES``),
  run as an argv without a shell. In ``ps aux | head`` only ``ps`` runs outside; the
  rest of the pipe runs in the box and reads its output on stdin.
* Write box (``changes`` true): the real system, writable, with network, but the files
  that run by themselves and Jarvis's own config mounted read-only (plan 2058-2060).

``execute`` runs an argv with a timeout and the request's cancel token: on cancel or
timeout the whole process group gets SIGTERM, then SIGKILL after ``KILL_GRACE``.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import shutil
import signal
import stat
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from linux_jarvis import errors
from linux_jarvis.core.events import CancelToken

#: Seconds between SIGTERM and SIGKILL.
KILL_GRACE = 2.0
#: Characters of output kept in memory; the rest is counted and dropped.
MAX_CAPTURE = 2_000_000

#: Secret folders and files hidden in the read box (plan 2027: ssh, gnupg, browser
#: profiles; and the keyring, other browsers' passwords, cloud and CLI credentials).
SECRET_DIRS = (
    ".ssh", ".gnupg", ".mozilla", "snap/firefox/common/.mozilla", ".config/google-chrome", ".config/chromium",
    ".config/BraveSoftware", ".config/microsoft-edge", ".config/vivaldi", ".config/opera", ".thunderbird",
    ".local/share/keyrings", ".password-store", ".config/rbw", ".local/share/rbw", ".cache/rbw",
    ".config/Bitwarden", ".pki", ".aws", ".azure", ".config/gcloud", ".kube", ".docker", ".config/gh",
    ".claude", ".var/app/org.mozilla.firefox/.mozilla", ".var/app/com.google.Chrome",
    # Flatpak and snap copies of browsers, mail and password managers.
    ".var/app/com.bitwarden.desktop", ".var/app/org.chromium.Chromium", ".var/app/com.brave.Browser",
    ".var/app/com.microsoft.Edge", ".var/app/com.vivaldi.Vivaldi", ".var/app/com.opera.Opera",
    ".var/app/io.gitlab.librewolf-community", ".var/app/com.github.Eloston.UngoogledChromium",
    ".var/app/org.mozilla.Thunderbird", ".var/app/org.keepassxc.KeePassXC", ".var/app/com.onepassword.OnePassword",
    "snap/chromium", "snap/brave", "snap/thunderbird", "snap/bitwarden", "snap/keepassxc",
    ".config/Bitwarden CLI", ".config/keepassxc", ".config/1Password",
)  # fmt: skip
SECRET_FILES = (".netrc", ".git-credentials", ".claude.json", ".pgpass", ".my.cnf", ".npmrc", ".pypirc")
#: Variables never passed into the read box (plan 2028, plus look-alike secrets).
UNSET_ENV = ("DBUS_SESSION_BUS_ADDRESS", "SSH_AUTH_SOCK", "GNOME_KEYRING_CONTROL", "GPG_AGENT_INFO")
#: ``bash -c`` must not read a start file: BASH_ENV/ENV would run one before the command.
STARTUP_ENV = ("BASH_ENV", "ENV")
#: The kernel's table of Unix sockets (one line per socket, path last).
UNIX_TABLE = Path("/proc/net/unix")
_SECRET_NAME = re.compile(r"TOKEN|SECRET|PASSW|API_?KEY|ACCESS_KEY|PRIVATE_KEY|CREDENTIAL", re.IGNORECASE)


def bwrap_path() -> str | None:
    return shutil.which("bwrap")


def _bwrap() -> str:
    path = bwrap_path()
    if path is None:
        raise errors.JarvisError(
            "commands cannot run safely: bubblewrap (bwrap) is not installed",
            "Install it with: sudo apt install bubblewrap",
            code="shell_no_bwrap",
        )
    return path


def read_box(command: str, *, cwd: Path, home: Path, env: Mapping[str, str]) -> list[str]:
    """argv of the read-only box (plan 2025-2029)."""
    cwd = Path(os.path.realpath(cwd))  # a link into /run or /tmp counts as its target
    argv = [
        _bwrap(),
        "--ro-bind", "/", "/",
        "--dev", "/dev",
        "--proc", "/proc",
        "--tmpfs", "/tmp",  # noqa: S108 - an empty tmpfs inside the box
        "--tmpfs", "/run",
        "--unshare-net", "--unshare-pid", "--unshare-ipc",
        "--new-session", "--die-with-parent",
    ]  # fmt: skip
    if cwd.is_relative_to("/run"):
        # /run holds the session bus, the Jarvis socket and the other desktop sockets.
        raise errors.JarvisError(
            f"commands without changes cannot run in {cwd}: /run holds the desktop's sockets",
            "Use another folder as cwd, or run with changes=true if you really must work there.",
            code="shell_cwd_run",
        )
    shown = tmp_folders_named(command)
    for folder in shown:
        argv += ["--ro-bind", str(folder), str(folder)]
    if cwd.is_relative_to("/tmp") and not any(cwd.is_relative_to(f) for f in shown):  # noqa: S108
        # The folder is under a hidden tmpfs: show it again, read-only. Before the
        # secret folders, so a home under /tmp still gets them hidden.
        argv += ["--ro-bind", str(cwd), str(cwd)]
    # A Unix socket on a path still answers through a read-only mount and with no
    # network: cover every listening one the box would see (X11, tmux, ibus, apps).
    secret_dirs = [home / d for d in SECRET_DIRS if (home / d).is_dir()]
    for sock in visible_sockets(cwd, shown=shown):
        if not any(Path(sock).is_relative_to(d) for d in secret_dirs):  # those are covered below
            argv += ["--ro-bind", "/dev/null", sock]
    for d in secret_dirs:
        argv += ["--tmpfs", str(d)]
    for f in SECRET_FILES:
        if (home / f).is_file():
            argv += ["--ro-bind", "/dev/null", str(home / f)]
    for var in sorted(_unset_names(env)):
        argv += ["--unsetenv", var]
    argv += ["--chdir", str(cwd), "bash", "-c", command]
    return argv


def _unset_names(env: Mapping[str, str]) -> set[str]:
    return set(UNSET_ENV) | set(STARTUP_ENV) | {k for k in env if _SECRET_NAME.search(k)}


def box_env(env: Mapping[str, str]) -> dict[str, str]:
    """The environment to start the read box with. ``--unsetenv`` only cleans the
    command's: bwrap and its pid 1 inside the box keep the one they were started
    with, and ``ps e`` in the box would print it."""
    drop = _unset_names(env)
    return {k: v for k, v in env.items() if k not in drop}


_TMP_PATH = re.compile(r"(?<![\w.~/-])/tmp/([^/\s'\"`;|&<>()*?\[$]+)")


def tmp_folders_named(command: str) -> list[Path]:
    """Folders right under /tmp that the command names (``find /tmp/x -name '*.md'``).

    /tmp is an empty tmpfs in the box, so without this a command reading /tmp/x saw
    nothing and its empty answer looked true. They are shown read-only, like a /tmp cwd.
    """
    found: list[Path] = []
    for name in _TMP_PATH.findall(command):
        folder = Path("/tmp") / name  # noqa: S108
        real = Path(os.path.realpath(folder))
        if folder.is_dir() and not folder.is_symlink() and real == folder and folder not in found:
            found.append(folder)
    return found


def _hidden(path: str, cwd: Path, shown: Sequence[Path] = ()) -> bool:
    """The box does not see ``path`` anyway (/run, or /tmp outside cwd and the shown folders)."""
    p = Path(path)
    if p.is_relative_to("/run"):
        return True
    if not p.is_relative_to("/tmp"):  # noqa: S108
        return False
    return not any(p.is_relative_to(d) for d in (cwd, *shown))


def visible_sockets(cwd: Path, table: Path = UNIX_TABLE, *, shown: Sequence[Path] = ()) -> list[str]:
    """Paths of the listening Unix sockets the read box would see.

    From the kernel's table (``/proc/net/unix``): every socket bound to a path, in
    this network namespace. shortcut: a socket bound in another namespace (a
    container sharing a folder) is not listed; evolve to a walk of cwd if one appears.
    """
    try:
        lines = table.read_text(errors="replace").splitlines()[1:]
    except OSError:
        return []
    found: list[str] = []
    for line in lines:
        parts = line.split(None, 7)
        if len(parts) < 8 or not parts[7].startswith("/"):
            continue  # unnamed or abstract (abstract ones stop at --unshare-net)
        path = os.path.realpath(parts[7])  # /var/run/x is /run/x
        if path in found or _hidden(path, cwd, shown):
            continue
        try:
            if stat.S_ISSOCK(os.lstat(path).st_mode):
                found.append(path)
        except OSError:
            continue
    return found


def write_box(command: str, *, cwd: Path, protected: Sequence[Path]) -> list[str]:
    """argv of the write box: the real system, with ``protected`` read-only.

    Folders that do not exist yet are created empty first, so a command cannot
    create them with something inside (``~/.config/autostart`` is the usual one).
    shortcut: a protected *file* that does not exist (``~/.bash_profile``) is not
    mounted, only classified (``commands.classify`` marks any write to it, or a copy
    into a folder that holds it, as sensitive). A mount point would leave an empty
    file behind, and an empty ``~/.bash_profile`` stops bash from reading
    ``~/.profile``. Evolve to a mount plus cleanup if a write route escapes the lists.
    """
    # --dev-bind: a plain bind is nodev, so /dev/null and /dev/urandom failed (task 12).
    # No --new-session: it put bash in a process group of its own, so a stop killed bwrap
    # and left the command running (task 17). ``execute`` already starts bwrap in a new
    # session, so the box has no controlling terminal (what --new-session guards against).
    # shortcut: a command that calls setsid itself escapes the stop; evolve to a cgroup.
    argv = [_bwrap(), "--bind", "/", "/", "--dev-bind", "/dev", "/dev", "--die-with-parent"]
    for p in protected:
        if not p.exists() and p.name in ("autostart", "systemd", "environment.d", "applications", "bin", "policy"):
            with contextlib.suppress(OSError):
                p.mkdir(mode=0o700, parents=True)
        if p.exists():
            argv += ["--ro-bind", str(p), str(p)]
    for var in STARTUP_ENV:
        argv += ["--unsetenv", var]
    argv += ["--chdir", str(cwd), "bash", "-c", command]
    return argv


@dataclass
class Execution:
    exit_code: int | None
    output: str
    timed_out: bool = False
    cancelled: bool = False


def _kill(proc: asyncio.subprocess.Process, sig: int) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(proc.pid, sig)


async def _read_all(stream: asyncio.StreamReader | None, sink: list[str], size: list[int]) -> None:
    if stream is None:
        return
    while chunk := await stream.read(65536):
        text = chunk.decode("utf-8", "replace")
        if size[0] < MAX_CAPTURE:
            sink.append(text[: MAX_CAPTURE - size[0]])
        size[0] += len(text)


async def execute(
    argv: Sequence[str],
    *,
    cwd: Path,
    timeout: float,
    cancel: CancelToken,
    env: Mapping[str, str] | None = None,
    stdin: int | None = None,
) -> Execution:
    """Run ``argv`` with stdout and stderr together. Never leaves a process behind."""
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            cwd=str(cwd),
            stdin=asyncio.subprocess.DEVNULL if stdin is None else stdin,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            start_new_session=True,
            env=dict(env) if env is not None else None,
        )
    except FileNotFoundError:
        raise errors.JarvisError(
            f"{argv[0]} is not installed",
            f"Install {os.path.basename(argv[0])} or use another command.",
            code="shell_not_found",
        ) from None
    chunks: list[str] = []
    size = [0]
    reader = asyncio.ensure_future(_read_all(proc.stdout, chunks, size))
    loop = asyncio.get_running_loop()

    def on_cancel() -> None:
        loop.call_soon_threadsafe(_kill, proc, signal.SIGTERM)

    remove = cancel.on_cancel(on_cancel)
    timed_out = False
    try:
        try:
            await asyncio.wait_for(asyncio.shield(proc.wait()), timeout)
        except TimeoutError:
            timed_out = True
            _kill(proc, signal.SIGTERM)
        if proc.returncode is None:
            try:
                await asyncio.wait_for(asyncio.shield(proc.wait()), KILL_GRACE)
            except TimeoutError:
                _kill(proc, signal.SIGKILL)
                await proc.wait()
        # A child that kept the pipe open (an app it started) must not hang the read;
        # it keeps running.
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(asyncio.shield(reader), KILL_GRACE)
    finally:
        remove()
        if not reader.done():
            reader.cancel()
        if proc.returncode is None:
            _kill(proc, signal.SIGKILL)
    output = "".join(chunks)
    if size[0] > MAX_CAPTURE:
        output += f"\n... {size[0] - MAX_CAPTURE} more characters were not kept"
    cancelled = cancel.cancelled and not timed_out
    code = None if (timed_out or cancelled) else proc.returncode
    return Execution(code, output, timed_out=timed_out, cancelled=cancelled)


async def execute_pipe(
    first: Sequence[str],
    rest: Sequence[str],
    *,
    cwd: Path,
    timeout: float,
    cancel: CancelToken,
    env: Mapping[str, str] | None = None,
) -> Execution:
    """``first`` (outside the box) piped into ``rest`` (the box). Exit code of ``rest``,
    like bash without pipefail. Errors of ``first`` come before the output."""
    r, w = os.pipe()
    try:
        head = await asyncio.create_subprocess_exec(
            *first,
            cwd=str(cwd),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=w,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )
    except FileNotFoundError:
        os.close(r)
        os.close(w)
        raise errors.JarvisError(
            f"{first[0]} is not installed", f"Install {first[0]} or use another command.", code="shell_not_found"
        ) from None
    os.close(w)
    errs: list[str] = []
    err_reader = asyncio.ensure_future(_read_all(head.stderr, errs, [0]))
    try:
        result = await execute(rest, cwd=cwd, timeout=timeout, cancel=cancel, stdin=r, env=env)
    finally:
        os.close(r)
        if head.returncode is None:
            _kill(head, signal.SIGTERM)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(head.wait(), KILL_GRACE)
        if head.returncode is None:
            _kill(head, signal.SIGKILL)
            await head.wait()
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(err_reader, KILL_GRACE)
    if errs:
        result.output = "".join(errs) + result.output
    return result


async def capture(argv: Sequence[str], *, timeout: float = 3.0) -> tuple[int | None, str]:
    """Small helper for the system reads around a change (old value, check after)."""
    res = await execute(argv, cwd=Path.home(), timeout=timeout, cancel=CancelToken())
    return res.exit_code, res.output.strip()
