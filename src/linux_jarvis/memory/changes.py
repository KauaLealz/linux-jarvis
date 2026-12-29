"""The change log of memory: what was added, changed or removed, so it can be undone.

Feeds ``jarvis memory`` (undo, M5) and the weekly summary (M6). One JSON line per
change in ``$state/memory/changes.jsonl`` (mode 0600). It holds the old text of an
item so an update can be undone; when the user forgets an item, every line about it
is erased too ("forgetting deletes the copies", M1). Lines older than 30 days go.
Owner: memory (K07, K26).
"""

from __future__ import annotations

import json
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from linux_jarvis.memory.files import Entry

KEEP_DAYS = 30


@dataclass(frozen=True)
class Change:
    n: int
    at: float
    op: str  # "add", "update", "delete", "undo"
    id: str
    kind: str
    source: str
    before: Entry | None = None
    after: Entry | None = None
    ref: int | None = None  # for "undo": the change it undid

    def to_json(self) -> dict[str, Any]:
        return {
            "n": self.n,
            "at": self.at,
            "op": self.op,
            "id": self.id,
            "kind": self.kind,
            "source": self.source,
            "before": self.before.to_dict() if self.before else None,
            "after": self.after.to_dict() if self.after else None,
            "ref": self.ref,
        }

    @classmethod
    def from_json(cls, d: dict[str, Any]) -> Change:
        return cls(
            n=int(d["n"]),
            at=float(d["at"]),
            op=str(d["op"]),
            id=str(d["id"]),
            kind=str(d.get("kind", "")),
            source=str(d.get("source", "")),
            before=Entry.from_dict(d["before"]) if d.get("before") else None,
            after=Entry.from_dict(d["after"]) if d.get("after") else None,
            ref=d.get("ref"),
        )


class ChangeLog:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()

    def _read(self) -> list[Change]:
        try:
            text = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return []
        out: list[Change] = []
        for line in text.splitlines():
            try:
                out.append(Change.from_json(json.loads(line)))
            except (ValueError, KeyError, TypeError):
                continue
        return out

    def _write(self, changes: list[Change]) -> None:
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp = self.path.with_name(f".{self.path.name}.{os.getpid()}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            for c in changes:
                fh.write(json.dumps(c.to_json(), ensure_ascii=False) + "\n")
        os.replace(tmp, self.path)

    def add(
        self,
        op: str,
        *,
        id: str,
        kind: str,
        source: str,
        before: Entry | None = None,
        after: Entry | None = None,
        ref: int | None = None,
        now: float | None = None,
    ) -> Change:
        with self._lock:
            existing = self._read()
            n = (existing[-1].n + 1) if existing else 1
            change = Change(n, now or time.time(), op, id, kind, source, before, after, ref)
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(change.to_json(), ensure_ascii=False) + "\n")
            return change

    def all(self) -> list[Change]:
        with self._lock:
            return self._read()

    def get(self, n: int) -> Change | None:
        return next((c for c in self.all() if c.n == n), None)

    def undone(self) -> set[int]:
        return {c.ref for c in self.all() if c.op == "undo" and c.ref is not None}

    def since(self, at: float) -> list[Change]:
        return [c for c in self.all() if c.at >= at]

    def last_undoable(self) -> Change | None:
        done = self.undone()
        for c in reversed(self.all()):
            if c.op != "undo" and c.n not in done:
                return c
        return None

    def purge(self, item_id: str) -> int:
        """Erase every line about an item (forgotten for good). Returns lines removed.

        By id only: another item that happens to hold the same text keeps its history."""
        with self._lock:
            changes = self._read()
            kept = [c for c in changes if c.id != item_id]
            if len(kept) != len(changes):
                self._write(kept)
            return len(changes) - len(kept)

    def prune(self, now: float | None = None, days: int = KEEP_DAYS) -> int:
        cutoff = (now or time.time()) - days * 86400
        with self._lock:
            changes = self._read()
            kept = [c for c in changes if c.at >= cutoff]
            if len(kept) != len(changes):
                self._write(kept)
            return len(changes) - len(kept)
