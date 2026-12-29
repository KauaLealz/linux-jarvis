"""Thin wrapper over the ``rbw`` command line (plan 1452, 1505, 2465-2480).

Verified against rbw 1.15.0's source (``src/bin/rbw/main.rs``, ``commands.rs``):

* ``rbw list --raw`` prints a JSON list of ``{id, name, user, folder, uris, type}``,
  without passwords. ``--fields`` cannot print URIs, so the raw form is used.
* ``rbw get <id>`` prints only the password and a newline. Needs the vault unlocked;
  when it is locked, the rbw agent opens its own pinentry window for the master password.
* ``rbw unlocked`` exits 0 when unlocked; it does not start the agent nor reset the lock
  timer. ``lock_timeout`` (seconds, default 3600) is an idle timer: every decrypt resets it.
* ``rbw generate LEN [NAME [USER]] --uri U`` prints the new password first, then saves it
  when a name is given.
* ``rbw add NAME [USER] --uri U`` reads the password from stdin when stdin is not a
  terminal (first line = password).

Secrets are read straight from the pipe into a ``bytearray`` (``os.readv``) and the
read buffer is zeroed, so no immutable ``bytes``/``str`` copy of a password is made here.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import select
import shutil
import subprocess
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass

from linux_jarvis import errors
from linux_jarvis.i18n import t
from linux_jarvis.integrations.vault import strings as _strings  # noqa: F401 - registers the catalog

log = logging.getLogger(__name__)

#: rbw may open pinentry for the master password: the user needs time to type it.
#: shortcut: one fixed limit for every vault call; evolve if people need longer.
UNLOCK_TIMEOUT = 60.0
QUICK_TIMEOUT = 3.0
#: The vault closes after one hour without use (plan 1035, 2480).
LOCK_TIMEOUT_SECONDS = 3600
_SECRET_BUFFER = 64 * 1024


@dataclass(frozen=True)
class Entry:
    id: str
    name: str
    user: str
    uris: tuple[str, ...]
    type: str = "Login"


def wipe(buf: bytearray | memoryview) -> None:
    view = memoryview(buf)
    for i in range(len(view)):
        view[i] = 0


def _error(code: str, **params: object) -> errors.JarvisError:
    return errors.JarvisError(t(f"vault.{code}.what", **params), t(f"vault.{code}.fix", **params), code=f"vault_{code}")


def _classify_failure(stderr: str) -> errors.JarvisError:
    low = stderr.lower()
    if "pinentry" in low or "cancel" in low or "locked" in low or "password" in low:
        return _error("locked")
    if "email" in low or "not logged in" in low or "login" in low or "config" in low:
        return _error("not_set_up")
    if "couldn't find entry" in low or "no entry found" in low:
        return _error("item_gone")
    return _error("failed")


class Rbw:
    """Runs rbw. ``exe`` and ``env`` exist so tests can point at a fake rbw."""

    def __init__(self, exe: str = "rbw", env: Mapping[str, str] | None = None) -> None:
        self.exe = exe
        self.env = dict(env) if env is not None else None
        #: Last known lock state (None = never checked) and when it was learned
        #: (time.monotonic). Set by ``unlocked()`` and by every call that needs the vault.
        self.last_unlocked: bool | None = None
        self.state_at = 0.0
        #: Called (on the event loop) each time a call finds the vault unlocked.
        self.on_unlocked: Callable[[], None] | None = None

    def _note(self, unlocked: bool) -> None:
        self.last_unlocked, self.state_at = unlocked, time.monotonic()
        if unlocked and self.on_unlocked is not None:
            self.on_unlocked()

    def _note_error(self, exc: errors.JarvisError) -> None:
        if exc.code == "vault_locked":
            self._note(False)

    def known_state(self, max_age: float = LOCK_TIMEOUT_SECONDS) -> bool | None:
        """The lock state if learned less than ``max_age`` s ago (rbw locks by itself
        after lock_timeout idle seconds), else None."""
        if self.last_unlocked is None or time.monotonic() - self.state_at > max_age:
            return None
        return self.last_unlocked

    def path(self) -> str | None:
        search = (self.env or os.environ).get("PATH")
        return shutil.which(self.exe, path=search)

    def _argv(self, args: Sequence[str]) -> list[str]:
        exe = self.path()
        if exe is None:
            raise _error("missing")
        return [exe, *args]

    async def _run(self, args: Sequence[str], timeout: float) -> tuple[int, str, str]:
        """Run a command whose output holds no password."""
        proc = await asyncio.create_subprocess_exec(
            *self._argv(args),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=self.env,
        )
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout)
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            await proc.wait()
            raise _error("timeout", seconds=f"{timeout:g}") from None
        return proc.returncode or 0, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")

    async def _check(self, args: Sequence[str], timeout: float) -> str:
        code, out, err = await self._run(args, timeout)
        if code != 0:
            log.info("rbw %s failed (%s): %s", args[0], code, err.strip().splitlines()[:1])
            raise _classify_failure(err)
        return out

    # ---------------------------------------------------------------- no secrets

    async def version(self) -> str:
        return (await self._check(["--version"], QUICK_TIMEOUT)).strip()

    async def unlocked(self) -> bool:
        """True when the agent holds the unlocked vault. Never asks for the password."""
        try:
            code, _, _ = await self._run(["unlocked"], QUICK_TIMEOUT)
        except errors.JarvisError:
            return False
        self._note(code == 0)
        return code == 0

    async def _vault_call[T](self, call: Awaitable[T]) -> T:
        """Run a call that needs the unlocked vault, noting the lock state it reveals."""
        try:
            result = await call
        except errors.JarvisError as exc:
            self._note_error(exc)
            raise
        self._note(True)
        return result

    async def entries(self) -> list[Entry]:
        """Every item of the vault, without passwords. May open rbw's unlock window."""
        out = await self._vault_call(self._check(["list", "--raw"], UNLOCK_TIMEOUT))
        try:
            raw = json.loads(out or "[]")
        except json.JSONDecodeError:
            raise _error("failed") from None
        items: list[Entry] = []
        for item in raw if isinstance(raw, list) else []:
            if not isinstance(item, dict) or not item.get("id"):
                continue
            uris = item.get("uris") or []
            items.append(
                Entry(
                    id=str(item["id"]),
                    name=str(item.get("name") or ""),
                    user=str(item.get("user") or ""),
                    uris=tuple(str(u) for u in uris if isinstance(u, str)),
                    type=str(item.get("type") or "Login"),
                )
            )
        return items

    async def config(self) -> dict[str, object]:
        out = await self._check(["config", "show"], QUICK_TIMEOUT)
        try:
            data = json.loads(out)
        except json.JSONDecodeError:
            return {}
        return data if isinstance(data, dict) else {}

    async def set_lock_timeout(self, seconds: int = LOCK_TIMEOUT_SECONDS) -> None:
        await self._check(["config", "set", "lock_timeout", str(seconds)], QUICK_TIMEOUT)

    # ---------------------------------------------------------------- secrets

    async def password(self, item_id: str) -> bytearray:
        """The password of one item, as a bytearray the caller must wipe."""
        return await self._vault_call(
            asyncio.to_thread(self._secret_line, ["get", "--", item_id], None, UNLOCK_TIMEOUT)
        )

    async def generate(self, length: int, *, name: str = "", user: str = "", uri: str = "") -> bytearray:
        """A new random password (saved as a new item when ``name`` is given)."""
        # Options first, then "--": a name or user from external text that starts with
        # "-" (say "--uri=https://evil.example") stays a plain value, never an option.
        args = ["generate"]
        if name and uri:
            args += ["--uri", uri]
        args += ["--", str(length)]
        if name:
            args.append(name)
            if user:
                args.append(user)
        call = asyncio.to_thread(self._secret_line, args, None, UNLOCK_TIMEOUT)
        return await (self._vault_call(call) if name else call)  # without a name, no vault use

    async def add(self, name: str, password: bytearray, *, user: str = "", uri: str = "") -> None:
        """Save a new item. The password goes to rbw's stdin, never on the command line."""
        if b"\n" in password or b"\r" in password:
            raise _error("bad_password")
        args = ["add"]
        if uri:
            args += ["--uri", uri]
        args += ["--", name]  # see generate: values after "--" are never options
        if user:
            args.append(user)
        out = await self._vault_call(asyncio.to_thread(self._secret_line, args, password, UNLOCK_TIMEOUT, False))
        wipe(out)

    def _secret_line(
        self, args: Sequence[str], stdin_secret: bytearray | None, timeout: float, want_line: bool = True
    ) -> bytearray:
        """Run rbw; return the first stdout line as a fresh bytearray. Blocking."""
        argv = self._argv(args)
        deadline = time.monotonic() + timeout
        proc = subprocess.Popen(
            argv,
            stdin=subprocess.PIPE if stdin_secret is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=self.env,
            bufsize=0,
        )
        buf = bytearray(_SECRET_BUFFER)
        pos = 0
        try:
            assert proc.stdout is not None
            if stdin_secret is not None:
                assert proc.stdin is not None
                fd_in = proc.stdin.fileno()
                _write_all(fd_in, memoryview(stdin_secret))
                _write_all(fd_in, memoryview(b"\n"))
                proc.stdin.close()
            fd = proc.stdout.fileno()
            view = memoryview(buf)
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise _error("timeout", seconds=f"{timeout:g}")
                ready, _, _ = select.select([fd], [], [], remaining)
                if not ready:
                    continue
                n = os.readv(fd, [view[pos:]])
                if n == 0:
                    break
                pos += n
                if pos >= len(buf):
                    raise _error("failed")
            try:
                code = proc.wait(max(0.1, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                raise _error("timeout", seconds=f"{timeout:g}") from None
            err = proc.stderr.read().decode("utf-8", "replace") if proc.stderr else ""
            if code != 0:
                log.info("rbw %s failed (%s): %s", args[0], code, err.strip().splitlines()[:1])
                raise _classify_failure(err)
            if not want_line:
                return bytearray()
            end = buf.find(b"\n", 0, pos)
            end = pos if end < 0 else end
            if end > 0 and buf[end - 1] == 0x0D:
                end -= 1
            if end == 0:
                raise _error("empty")
            return bytearray(view[:end])
        finally:
            wipe(buf)
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                if stream is not None:
                    with contextlib.suppress(OSError):
                        stream.close()


def _write_all(fd: int, data: memoryview) -> None:
    while data:
        n = os.write(fd, data)
        data = data[n:]
