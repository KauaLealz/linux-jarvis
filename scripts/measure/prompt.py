"""Every step explains what it will do and waits: Enter runs it, Esc skips it, q quits.

Keys are read one at a time (cbreak mode) only when stdin is a terminal. Without one, or
with ``--yes``, every step runs at once (``--simulate`` and the tests).
"""

from __future__ import annotations

import contextlib
import select
import sys
import time
from collections.abc import Callable, Iterator
from typing import TextIO

ENTER = "enter"
ESC = "esc"
QUIT = "quit"


class Quit(Exception):
    """The user pressed q."""


def _tty_key(stream: TextIO) -> str:
    import termios
    import tty

    fd = stream.fileno()
    old = termios.tcgetattr(fd)
    try:
        tty.setcbreak(fd)
        while True:
            ch = stream.read(1)
            if ch in ("\n", "\r"):
                return ENTER
            if ch == "\x1b":
                # A lone Esc; an arrow key sends Esc + more bytes right away (ignore those).
                if select.select([stream], [], [], 0.05)[0]:
                    while select.select([stream], [], [], 0.01)[0]:
                        stream.read(1)
                    continue
                return ESC
            if ch in ("q", "Q"):
                return QUIT
            if ch == "":
                return QUIT
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)


class Prompter:
    def __init__(
        self,
        *,
        interactive: bool,
        out: TextIO | None = None,
        key: Callable[[], str] | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.interactive = interactive
        self.out = out or sys.stdout
        self._key = key or (lambda: _tty_key(sys.stdin))
        self._sleep = sleep

    def info(self, text: str = "") -> None:
        print(text, file=self.out, flush=True)

    def _wait(self, hint: str) -> bool:
        if not self.interactive:
            return True
        self.info(hint)
        key = self._key()
        if key == QUIT:
            raise Quit
        return key == ENTER

    def step(self, title: str, explain: str) -> bool:
        """Show the step; True when the user pressed Enter, False on Esc (skip)."""
        self.info("")
        self.info(f"== {title}")
        self.info(explain.strip())
        return self._wait("   [Enter] start   [Esc] skip this step   [q] quit")

    def go(self, text: str) -> bool:
        """One item inside a step: True on Enter, False on Esc (skip the rest of the step)."""
        self.info(text)
        return self._wait("   [Enter] go   [Esc] skip")

    def countdown(self, seconds: int, text: str) -> None:
        if not self.interactive:
            return
        for left in range(seconds, 0, -1):
            print(f"\r{text} {left} ", end="", file=self.out, flush=True)
            self._sleep(1)
        print("\r" + " " * (len(text) + 6) + "\r", end="", file=self.out, flush=True)

    @contextlib.contextmanager
    def live(self, text: str) -> Iterator[Callable[[str], None]]:
        """A one-line status that updates in place (long recordings)."""

        last = [""]

        def update(extra: str) -> None:
            last[0] = extra
            if self.interactive:
                print(f"\r{text} {extra}   ", end="", file=self.out, flush=True)

        try:
            yield update
        finally:
            print(f"\r{text} {last[0]}" if self.interactive else f"{text} {last[0]}", file=self.out, flush=True)
