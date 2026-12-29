"""Copy a password to the clipboard and clear it 30 s later (S2, plan 1023-1024).

The copy runs ``wl-copy --foreground`` (Wayland) or ``xclip -quiet`` (X11) as a child
process that serves the clipboard until someone else copies. After 30 s, if our child
still owns the clipboard, it is stopped and the clipboard cleared (GNOME keeps the last
text when its owner exits, so stopping alone is not enough). If the user copied
something else meanwhile, the child has already exited and nothing is touched.
The password is written into the child's stdin straight from the bytearray.

Saving a password the user copied (S2 "save") reads the clipboard with ``wl-paste`` or
``xclip -o`` straight into a bytearray the caller wipes; it is never a ``str``.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import select
import shutil
import subprocess
import time
from collections.abc import Mapping

from linux_jarvis import errors
from linux_jarvis.i18n import t
from linux_jarvis.integrations.vault import strings as _strings  # noqa: F401 - registers the catalog

log = logging.getLogger(__name__)

CLEAR_AFTER = 30.0
#: How long a clipboard tool may take to fail at start (no Wayland/X server, bad flags).
START_CHECK = 0.2
#: Longest password read from the clipboard, in bytes; more is not a password.
MAX_PASTE = 1024
PASTE_TIMEOUT = 3.0


def _no_tool() -> errors.JarvisError:
    return errors.JarvisError(t("vault.no_clipboard.what"), t("vault.no_clipboard.fix"), code="vault_no_clipboard")


def _empty() -> errors.JarvisError:
    return errors.JarvisError(
        t("vault.empty_clipboard.what"), t("vault.empty_clipboard.fix", max=MAX_PASTE), code="vault_empty_clipboard"
    )


def _paste_failed(tool: str) -> errors.JarvisError:
    return errors.JarvisError(
        t("vault.paste_failed.what", tool=tool),
        t("vault.clipboard_failed.fix", tool=tool),
        code="vault_clipboard_failed",
    )


def _tool_failed(tool: str, code: int) -> errors.JarvisError:
    return errors.JarvisError(
        t("vault.clipboard_failed.what", tool=tool, code=code),
        t("vault.clipboard_failed.fix", tool=tool),
        code="vault_clipboard_failed",
    )


class Clipboard:
    def __init__(self, env: Mapping[str, str] | None = None, clear_after: float = CLEAR_AFTER) -> None:
        self.env = dict(env) if env is not None else None
        self.clear_after = clear_after
        self._tasks: set[asyncio.Task[None]] = set()

    def _environ(self) -> Mapping[str, str]:
        return self.env if self.env is not None else os.environ

    def commands(self) -> tuple[list[str], list[str]] | None:
        """(copy argv, clear argv) for this session, or None without a clipboard tool."""
        env = self._environ()
        path = env.get("PATH")
        if env.get("WAYLAND_DISPLAY") and (exe := shutil.which("wl-copy", path=path)):
            return [exe, "--foreground", "--type", "text/plain"], [exe, "--clear"]
        if env.get("DISPLAY") and (exe := shutil.which("xclip", path=path)):
            return [exe, "-selection", "clipboard", "-quiet"], [exe, "-selection", "clipboard", "-i", "/dev/null"]
        return None

    def paste_command(self) -> list[str] | None:
        """argv that prints the clipboard text for this session, or None without a tool."""
        env = self._environ()
        path = env.get("PATH")
        if env.get("WAYLAND_DISPLAY") and (exe := shutil.which("wl-paste", path=path)):
            return [exe, "--no-newline", "--type", "text/plain"]
        if env.get("DISPLAY") and (exe := shutil.which("xclip", path=path)):
            return [exe, "-selection", "clipboard", "-o"]
        return None

    async def read_secret(self) -> bytearray:
        """The clipboard text as a bytearray the caller must wipe (one line, at most
        ``MAX_PASTE`` bytes; a trailing line break is dropped). Empty, several lines or
        too long: an error, and nothing is kept."""
        argv = self.paste_command()
        if argv is None:
            raise _no_tool()
        return await asyncio.to_thread(self._read, argv)

    def _read(self, argv: list[str]) -> bytearray:
        proc = subprocess.Popen(
            argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=self.env, bufsize=0
        )
        buf = bytearray(MAX_PASTE + 3)  # a password, a trailing "\r\n", one byte to see "too long"
        pos = 0
        deadline = time.monotonic() + PASTE_TIMEOUT
        try:
            assert proc.stdout is not None
            fd = proc.stdout.fileno()
            while pos < len(buf):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise _paste_failed(os.path.basename(argv[0]))
                ready, _, _ = select.select([fd], [], [], remaining)
                if ready:
                    with memoryview(buf) as view, view[pos:] as rest:
                        n = os.readv(fd, [rest])
                    if n == 0:
                        break
                    pos += n
            end = pos
            while end and buf[end - 1] in (0x0A, 0x0D):
                end -= 1
            # wl-paste prints nothing (exit 1) on an empty clipboard: empty too.
            if end == 0 or end > MAX_PASTE or buf.find(b"\n", 0, end) >= 0 or buf.find(b"\r", 0, end) >= 0:
                raise _empty()
            return buf[:end]
        finally:
            for i in range(len(buf)):
                buf[i] = 0
            if proc.poll() is None:
                proc.kill()
            proc.wait()
            if proc.stdout is not None:
                proc.stdout.close()

    async def copy_secret(self, secret: bytearray) -> None:
        """Put ``secret`` on the clipboard; it is cleared after ``clear_after`` seconds.
        The caller still owns (and wipes) ``secret``."""
        cmds = self.commands()
        if cmds is None:
            raise _no_tool()
        copy, clear = cmds
        proc = await asyncio.to_thread(self._start, copy, secret)
        task = asyncio.get_running_loop().create_task(self._clear_later(proc, clear))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _start(self, argv: list[str], secret: bytearray) -> subprocess.Popen[bytes]:
        proc = subprocess.Popen(
            argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=self.env,
            bufsize=0,
            start_new_session=True,  # survives a Ctrl+C in a jarvis terminal
        )
        assert proc.stdin is not None
        try:
            data = memoryview(secret)
            fd = proc.stdin.fileno()
            while data:
                n = os.write(fd, data)
                data = data[n:]
        finally:
            proc.stdin.close()
        try:
            code = proc.wait(START_CHECK)
        except subprocess.TimeoutExpired:
            return proc  # still serving the clipboard: copied
        if code != 0:
            raise _tool_failed(os.path.basename(argv[0]), code)
        return proc  # exited at once with success: someone else copied already

    async def _clear_later(self, proc: subprocess.Popen[bytes], clear: list[str]) -> None:
        try:
            await asyncio.to_thread(proc.wait, self.clear_after)
            return  # someone else copied: the clipboard is not ours any more
        except subprocess.TimeoutExpired:
            pass
        except asyncio.CancelledError:
            pass
        await asyncio.to_thread(self._stop_and_clear, proc, clear)

    def _stop_and_clear(self, proc: subprocess.Popen[bytes], clear: list[str]) -> None:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(2)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        try:
            # No pipes: xclip forks a child that serves the empty selection and would hold
            # captured pipes open until the timeout.
            subprocess.run(
                clear, env=self.env, timeout=3, check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            log.warning("could not clear the clipboard: %s", exc)

    @property
    def pending(self) -> int:
        return len(self._tasks)

    async def aclose(self) -> None:
        """Clear now whatever is still pending (daemon stop)."""
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.gather(*tasks, return_exceptions=True)
