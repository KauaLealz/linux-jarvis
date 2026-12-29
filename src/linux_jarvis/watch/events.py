"""What the watcher notices, without Claude (plan 2250-2271).

* trigger words ("erro", "falhou", "failed", "denied", ...) and the once-a-day rule;
* the timeline of windows, notifications, terminals and hooks that goes into a look.

Nothing here reads a window. Owner: watch (K22).
"""

from __future__ import annotations

import datetime as dt
import re
import time
import unicodedata
from collections import deque
from dataclasses import dataclass
from typing import Literal

# shortcut: re-exported only for tray/service.py, which still imports LookChanged from
# here; drop it once tray imports it from core.events (docs/dev/requests/watch.md).
from linux_jarvis.core.events import LookChanged as LookChanged

# --------------------------------------------------------------------------- triggers

#: Words that mark a trigger (plan 2271). Matched on whole words, accents ignored.
TRIGGER_WORDS: tuple[str, ...] = (
    "erro",
    "error",
    "errors",
    "erros",
    "falhou",
    "falha",
    "failed",
    "failure",
    "fail",
    "denied",
    "negado",
    "negada",
    "recusado",
    "exception",
    "excecao",
    "traceback",
    "fatal",
    "crash",
    "crashed",
    "travou",
    "panic",
    "not responding",
    "nao esta respondendo",
    "segmentation fault",
    "permission denied",
    "permissao negada",
    "unauthorized",
    "forbidden",
)


def fold(text: str) -> str:
    """Lowercase without accents ("Exceção" -> "excecao")."""
    norm = unicodedata.normalize("NFKD", text.lower())
    return "".join(c for c in norm if not unicodedata.combining(c))


_TRIGGER_RE = re.compile(r"\b(" + "|".join(re.escape(w) for w in TRIGGER_WORDS) + r")\b")
_DIGITS = re.compile(r"\d+")
_SPACES = re.compile(r"\s+")


def trigger_line(text: str) -> str | None:
    """The first line of ``text`` holding a trigger word, or None."""
    for line in text.splitlines():
        if _TRIGGER_RE.search(fold(line)):
            return line.strip()
    return None


def trigger_key(source: str, line: str) -> str:
    """Same trigger = same source and same line, ignoring digits, case and spacing."""
    return f"{source}|{_SPACES.sub(' ', _DIGITS.sub('#', fold(line))).strip()[:160]}"


class TriggerLog:
    """The same trigger counts once per day (plan 2272)."""

    def __init__(self) -> None:
        # shortcut: kept in memory, so a daemon restart lets a trigger count again the
        # same day; persist in state_dir if that turns out to be noisy.
        self._seen: dict[str, dt.date] = {}

    def seen_today(self, key: str, now: float | None = None) -> bool:
        return self._seen.get(key) == dt.date.fromtimestamp(now if now is not None else time.time())

    def mark(self, key: str, now: float | None = None) -> None:
        """Counted: call it once a look with this trigger has run, so a trigger that
        expired unlooked (or was refused) can count later the same day."""
        today = dt.date.fromtimestamp(now if now is not None else time.time())
        if len(self._seen) > 2000:
            self._seen = {k: d for k, d in self._seen.items() if d == today}
        self._seen[key] = today

    def first_today(self, key: str, now: float | None = None) -> bool:
        if self.seen_today(key, now):
            return False
        self.mark(key, now)
        return True


# --------------------------------------------------------------------------- timeline


@dataclass(frozen=True)
class Entry:
    at: float
    kind: Literal["window", "notification", "terminal", "hook", "download", "call"]
    app: str
    text: str


class Timeline:
    """The last few things the watcher noticed, newest last (for the look summary)."""

    def __init__(self, keep: int = 40, horizon: float = 900.0) -> None:
        self._items: deque[Entry] = deque(maxlen=keep)
        self.horizon = horizon

    def add(self, entry: Entry) -> None:
        last = self._items[-1] if self._items else None
        if last and (last.kind, last.app, last.text) == (entry.kind, entry.app, entry.text):
            return  # same window polled again
        self._items.append(entry)

    def recent(self, kind: str, since: float | None = None, now: float | None = None) -> list[Entry]:
        now = now if now is not None else time.time()
        start = since if since is not None else now - self.horizon
        return [e for e in self._items if e.kind == kind and e.at >= start]


#: Window titles that reveal a private browser window (never shown, plan 332).
_PRIVATE_TITLE = re.compile(
    r"private browsing|navegacao privativa|navegacao anonima|janela anonima|incognito|\(anonima\)"
)


def private_title(title: str) -> bool:
    """Heuristic for titles of private windows, for events that carry no private flag."""
    return bool(_PRIVATE_TITLE.search(fold(title)))
