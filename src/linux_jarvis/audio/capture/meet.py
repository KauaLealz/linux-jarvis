"""Speaker names from Google Meet captions and the mic button (O4, mute rule; plan 2236-2249).

Captions are read every second. Each transcript line takes the name of the most similar
caption seen within 3 s of it; with no match it stays without a name (never guessed).
"""

from __future__ import annotations

import re
import time
import unicodedata
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Any

from linux_jarvis import errors
from linux_jarvis.core.events import CancelToken
from linux_jarvis.desktop.api import WindowInfo

WINDOW_S = 3.0
MIN_SIMILARITY = 0.5
MIN_WORDS = 3  # words of the line found in the caption (all of them for a shorter line)
MARGIN = 0.2  # the best name must beat every other name by this much, or no name
KEEP_S = 60.0
#: Meet shows the user's own captions under these names; the mic track already says "you".
SELF_NAMES = frozenset({"you", "você", "voce", "eu"})
BROWSERS = ("firefox", "chrome", "chromium", "brave", "vivaldi", "edge", "opera")


@dataclass(frozen=True)
class Caption:
    name: str
    text: str


@dataclass
class _Seen:
    name: str
    text: str
    first: float
    last: float


def words(text: str) -> list[str]:
    plain = unicodedata.normalize("NFKD", text.lower())
    plain = "".join(c for c in plain if not unicodedata.combining(c))
    return re.findall(r"[a-z0-9]+", plain)


def _matched(a: list[str], b: list[str]) -> int:
    return sum(block.size for block in SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks())


def similarity(line: str, caption: str) -> float:
    """Share of the line's words found, in order, in the caption (0..1)."""
    a, b = words(line), words(caption)
    if not a or not b:
        return 0.0
    return _matched(a, b) / len(a)


class CaptionBook:
    """Captions seen recently, merged while a speaker's caption keeps growing."""

    def __init__(self) -> None:
        self._seen: list[_Seen] = []

    def add(self, captions: Sequence[Caption], now: float) -> None:
        for cap in captions:
            name, text = cap.name.strip(), cap.text.strip()
            if not name or not text or name.lower() in SELF_NAMES:
                continue
            for seen in reversed(self._seen):
                if seen.name == name and (text.startswith(seen.text[:20]) or seen.text.startswith(text[:20])):
                    seen.text = text if len(text) >= len(seen.text) else seen.text
                    seen.last = now
                    break
            else:
                self._seen.append(_Seen(name, text, now, now))
        self._seen = [s for s in self._seen if now - s.last <= KEEP_S]

    def name_for(self, text: str, start: float, end: float) -> str | None:
        """The name of the clearly most similar caption; None when no caption matches
        enough words, or two names match about as well (never guessed, plan 789-791)."""
        line = words(text)
        if not line:
            return None
        need = min(MIN_WORDS, len(line))
        scores: dict[str, float] = {}
        for seen in self._seen:
            if seen.last < start - WINDOW_S or seen.first > end + WINDOW_S:
                continue
            matched = _matched(line, words(seen.text))
            if matched >= need:
                scores[seen.name] = max(scores.get(seen.name, 0.0), matched / len(line))
        ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
        if not ranked or ranked[0][1] < MIN_SIMILARITY:
            return None
        if len(ranked) > 1 and ranked[0][1] - ranked[1][1] < MARGIN:
            return None
        return ranked[0][0]


# --------------------------------------------------------------------- reading Meet

_ELEMENT = re.compile(r'^\s*\[\d+\]\s+(?P<role>[a-z][a-z _-]*?)\s+"(?P<name>(?:[^"\\]|\\.)*)"', re.IGNORECASE)
_CAPTION_REGION = re.compile(r"^(captions|legendas)$", re.IGNORECASE)
_MIC_BUTTON = re.compile(
    r"(?P<verb>turn off|turn on|desativar|ativar)\s+(o\s+|the\s+)?micro(phone|fone)", re.IGNORECASE
)


def _elements(snapshot: str) -> list[tuple[str, str]]:
    out = []
    for line in snapshot.splitlines():
        m = _ELEMENT.match(line)
        if m:
            out.append((m.group("role").lower(), m.group("name").replace('\\"', '"')))
    return out


def parse_captions(snapshot: str) -> list[Caption]:
    """Captions from a numbered window snapshot.

    shortcut: heuristic over ``look`` text (a "Captions" region, then name/text pairs);
    evolve to a structured desktop captions read (requests/desktop.md) when it exists,
    and adjust here when Meet changes its page (plan risk 3018-3021).
    """
    elems = _elements(snapshot)
    start = next((i for i, (_r, n) in enumerate(elems) if _CAPTION_REGION.match(n.strip())), None)
    if start is None:
        return []
    out: list[Caption] = []
    pending: str | None = None
    for role, name in elems[start + 1 :]:
        if role in ("region", "landmark", "toolbar"):
            break  # the captions area ended
        if role in ("button", "image", "img") or not name.strip():
            continue
        is_name = len(name) <= 40 and len(name.split()) <= 4 and not re.search(r"[.?!,]$", name)
        if pending is None and is_name:
            pending = name
        elif pending is not None:
            out.append(Caption(pending, name))
            pending = None
    return out


def parse_muted(snapshot: str) -> bool | None:
    """True when the Meet mic is off, False when on, None when the button is not visible."""
    for role, name in _elements(snapshot):
        if role not in ("button", "toggle button", "push button"):
            continue
        m = _MIC_BUTTON.search(name)
        if m:
            return m.group("verb").lower() in ("turn on", "ativar")
    return None


def is_browser(app: str) -> bool:
    return any(b in app.lower() for b in BROWSERS)


def is_chrome(app: str) -> bool:
    return "chrome" in app.lower() or "chromium" in app.lower()


class MeetReader:
    """Reads the Meet window of a browser through the desktop backend.

    Each window it picks is first checked once through policy (``authorize``: a ``look``
    read with the tab's site, so a blocked site is refused and the read is in the action
    log, like the look tool). The reads every second then go straight to the desktop
    backend, which would otherwise log one action per second. shortcut: one full window
    read per second; evolve to the desktop captions call (requests/desktop.md).
    """

    def __init__(
        self, desktop: Callable[[], Any], authorize: Callable[[WindowInfo], Awaitable[bool]] | None = None
    ) -> None:
        self._desktop = desktop  # a getter: the desktop backend may register after capture
        self._authorize = authorize
        self._allowed: dict[str, bool] = {}  # window id -> policy's verdict, asked once
        self._window: WindowInfo | None = None
        self._window_at = 0.0

    async def window(self, app: str) -> WindowInfo | None:
        if not is_browser(app):
            return None
        if self._window is not None and time.monotonic() - self._window_at < 10:
            return self._window
        try:
            win = await self._desktop().window("Meet")
        except errors.JarvisError:
            win = None
        ok = win is not None and win.app == app and "meet" in win.title.lower() and not win.private
        if ok and win is not None and self._authorize is not None:
            if win.id not in self._allowed:
                self._allowed[win.id] = await self._authorize(win)
            ok = self._allowed[win.id]
        self._window, self._window_at = (win if ok else None), time.monotonic()
        return self._window

    async def read(self, window: WindowInfo) -> tuple[list[Caption], bool | None]:
        desktop = self._desktop()
        captions_fn: Any = getattr(desktop, "captions", None)
        if captions_fn is not None:  # the structured read, once desktop provides it
            caps, muted = await captions_fn(window)
            return [Caption(n, x) for n, x in caps], muted
        snap = await desktop.look(window, find=None, image=False, cancel=CancelToken())
        return parse_captions(snap.text), parse_muted(snap.text)
