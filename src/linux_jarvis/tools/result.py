"""How tools answer Claude (plan lines 1794-1801).

* Errors are text: ``ok: false`` with the reason in one line and the suggested next
  step. No exception ever reaches Claude.
* Long text becomes a file: Claude gets the head, the tail and the path.

Owner: foundation (K02). Shared contract.
"""

from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass
from pathlib import Path

from linux_jarvis.errors import JarvisError

#: Text longer than this goes to a file (characters).
LIMIT = 4000
HEAD = 1500
TAIL = 1000


def _one_line(text: str) -> str:
    return re.sub(r"\s*\n\s*", " ", text).strip()


@dataclass(frozen=True)
class ToolResult:
    ok: bool
    text: str = ""  # body for ok results
    reason: str = ""  # one line, for failures
    next: str = ""  # suggested next step, for failures
    image: str | None = None  # path of a PNG to send as an image block (look image=true)

    def to_text(self) -> str:
        if self.ok:
            return self.text or "ok"
        lines = ["ok: false", f"reason: {_one_line(self.reason) or 'unknown'}"]
        if self.next:
            lines.append(f"next: {_one_line(self.next)}")
        if self.text:  # a failure may carry a body, e.g. the window's new list (plan 1800)
            lines.append(self.text)
        return "\n".join(lines)


def ok(text: str = "", *, image: str | None = None) -> ToolResult:
    return ToolResult(True, text, image=image)


def fail(reason: str, next: str = "", *, text: str = "") -> ToolResult:
    return ToolResult(False, text, reason=reason, next=next)


def from_error(exc: JarvisError) -> ToolResult:
    return fail(exc.what, exc.fix)


def shorten(text: str, *, tool: str, outputs_dir: Path, limit: int = LIMIT) -> str:
    """Return ``text`` as is, or head + tail + path of a file holding all of it."""
    if len(text) <= limit:
        return text
    outputs_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    name = f"{time.strftime('%Y%m%d-%H%M%S')}-{tool}-{os.getpid()}-{time.monotonic_ns() % 10**6}.txt"
    path = outputs_dir / name
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)
    omitted = len(text) - HEAD - TAIL
    return f"{text[:HEAD]}\n... {omitted} characters omitted; full text: {path}\n{text[-TAIL:]}"
