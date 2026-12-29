"""Turn streamed text into speakable sentences and on-screen blocks (plan 1588-1590, base prompt).

Claude's text arrives in small chunks. Each finished sentence becomes one ``say`` event so the
first one can play while Claude keeps writing. ``<show>...</show>`` blocks are cut out and
returned on their own: they appear on screen and are never spoken.

Safety net for V7 (links, code and lists are shown, never spoken): the prompt asks Claude to
put them in ``<show>``, and it does not always do it. A sentence with a link, a file path or
code in backticks, a list line or a fenced code block outside ``<show>`` is held and shown as
one block (in order, before the next spoken sentence). A single plain word in backticks
(`` `site` ``, `` `.md` ``) is spoken without the backticks.

Pure logic, no I/O. Owner: core (K03).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

OPEN = "<show>"
CLOSE = "</show>"

# A sentence ends at . ! ? … (optionally followed by closing quotes or brackets) and then
# whitespace, or at a line break. "3.5", "e.g.x" and "jarvis.sock" do not split.
_END = re.compile(r"[.!?…]+[\"'”’)\]]*(?=\s)|\n")

_URL = re.compile(r"\b(?:https?://|www\.)\S")
# "~/code", "./x", "../x", "/a/b"; not "e/ou", "24/7" or "km/h" (a word right before the "/").
_PATH = re.compile(r"(?<![\w/:])(?:~/|\.{1,2}/|/[^\s/]+/)\S")
_CODE = re.compile(r"`([^`\n]+)`")
_WORD = re.compile(r"\.?[^\W_][\w.\-]*")  # one plain word: spoken without the backticks
_LIST = re.compile(r"[ \t]*(?:[-*•][ \t]|\d{1,2}[.)](?:\s|$))")
_FENCE = re.compile(r"[ \t]*```")


@dataclass(frozen=True)
class Piece:
    """One output unit: a sentence to speak (``text``) or a block to show (``show``)."""

    text: str = ""
    show: str = ""


class SpeechSplitter:
    """Feed chunks with ``feed``; call ``flush`` at the end of the turn.

    shortcut: abbreviations such as "Dr. Silva" split into two sentences; harmless for
    speech (a short pause). Evolve with a per-language abbreviation list if users notice.
    """

    def __init__(self) -> None:
        self._buf = ""
        self._in_show = False
        self._show = ""
        self.spoken: list[str] = []
        self.shown: list[str] = []
        self._aside = ""  # raw text held to be shown instead of spoken (V7)
        self._bol = True  # the next piece starts a line
        self._list_line = False  # inside a list line until its line break
        self._fence = False  # inside a ``` block

    def feed(self, chunk: str) -> list[Piece]:
        self._buf += chunk
        return self._drain(final=False)

    def flush(self) -> list[Piece]:
        return self._drain(final=True)

    def _drain(self, *, final: bool) -> list[Piece]:
        out: list[Piece] = []
        while True:
            if self._in_show:
                end = self._buf.find(CLOSE)
                if end < 0:
                    if final:  # unclosed block at the end: show what we have
                        self._show += self._buf
                        self._buf = ""
                        self._emit_show(out)
                    else:
                        keep = _partial_tag_len(self._buf, CLOSE)
                        self._show += self._buf[: len(self._buf) - keep]
                        self._buf = self._buf[len(self._buf) - keep :]
                    return out
                self._show += self._buf[:end]
                self._buf = self._buf[end + len(CLOSE) :]
                self._in_show = False
                self._emit_show(out)
                continue
            start = self._buf.find(OPEN)
            speak_part = self._buf if start < 0 else self._buf[:start]
            # Speak every complete sentence before the block (or in the whole buffer).
            consumed = 0
            for m in _END.finditer(speak_part):
                self._emit_text(out, speak_part[consumed : m.end()])
                consumed = m.end()
            if start >= 0:
                self._emit_text(out, speak_part[consumed:])  # text right before <show> is a sentence
                self._buf = self._buf[start + len(OPEN) :]
                self._in_show = True
                continue
            rest = speak_part[consumed:]
            if final:
                self._emit_text(out, rest)
                self._buf = ""
                self._emit_aside(out)
                return out
            # Not final: keep the unfinished sentence (and any "...<sh" that may become a tag).
            self._buf = rest
            return out

    def _emit_text(self, out: list[Piece], raw: str) -> None:
        if not raw:
            return
        at_bol, self._bol = self._bol, raw.endswith("\n")
        if at_bol and _FENCE.match(raw):
            self._fence = not self._fence
            self._aside += raw
            return
        if self._fence:
            self._aside += raw
            return
        self._list_line = self._list_line or (at_bol and _LIST.match(raw) is not None)
        if self._list_line or _unspeakable(raw):
            self._aside += raw
            self._list_line = self._list_line and not self._bol
            return
        text = " ".join(_CODE.sub(r"\1", raw).split())
        if not text:
            self._aside += raw if self._aside else ""  # keep the held block's line breaks
        else:
            self._emit_aside(out)
            self.spoken.append(text)
            out.append(Piece(text=text))

    def _emit_aside(self, out: list[Piece]) -> None:
        block = "\n".join(" ".join(line.split()) for line in self._aside.splitlines() if line.strip())
        self._aside = ""
        if block:
            self.shown.append(block)
            out.append(Piece(show=block))

    def _emit_show(self, out: list[Piece]) -> None:
        self._emit_aside(out)
        self._bol = True
        block = self._show.strip("\n")
        self._show = ""
        if block.strip():
            self.shown.append(block)
            out.append(Piece(show=block))

    @property
    def produced(self) -> bool:
        """Something was said or shown (or is held to be shown)."""
        return bool(self.spoken or self.shown or self._aside.strip())

    @property
    def answer(self) -> str:
        """Everything spoken so far, one string (``turns.answer``)."""
        return " ".join(self.spoken)


def _unspeakable(text: str) -> bool:
    """A link, a path or code (more than one plain word in backticks): read, not heard."""
    if _URL.search(text) or _PATH.search(text):
        return True
    return any(not _WORD.fullmatch(code) for code in _CODE.findall(text))


def _partial_tag_len(text: str, tag: str) -> int:
    """Length of the longest suffix of ``text`` that is a proper prefix of ``tag``."""
    for n in range(min(len(tag) - 1, len(text)), 0, -1):
        if text.endswith(tag[:n]):
            return n
    return 0


def strip_show(text: str) -> tuple[str, list[str]]:
    """Whole-text variant: (spoken text, show blocks)."""
    s = SpeechSplitter()
    s.feed(text)
    s.flush()
    return s.answer, s.shown
