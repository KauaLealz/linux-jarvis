"""The ``turns`` table of jarvis.db: one row per request, from start to end (plan 2326-2330).

shortcut: synchronous sqlite on the core loop (each write is well under 1 ms with WAL).
Evolve to a writer thread if ``busy_timeout`` waits ever show up in the request timings.
Owner: core (K03).
"""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any

from linux_jarvis.core.api import ToolOutcome
from linux_jarvis.core.strings import err
from linux_jarvis.memory import db
from linux_jarvis.policy.types import Category


class TurnStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._conn: sqlite3.Connection | None = None

    def _db(self) -> sqlite3.Connection:
        if self._conn is None:
            self._conn = db.connect(self.path)
        return self._conn

    def start(self, origin: str, request: str) -> int:
        """Raises JarvisError ``disk_full`` when the disk is full (plan 2619-2684: it says so)."""
        try:
            cur = self._db().execute(
                "INSERT INTO turns (started, origin, request, state) VALUES (?, ?, ?, 'running')",
                (time.time(), origin, request),
            )
        except sqlite3.OperationalError as exc:
            if exc.sqlite_errorcode & 0xFF == sqlite3.SQLITE_FULL:
                raise err("disk_full") from exc
            raise
        return int(cur.lastrowid or 0)

    def finish(self, turn_id: int, *, answer: str, model: str, trips: int, state: str) -> None:
        self._db().execute(
            "UPDATE turns SET ended = ?, answer = ?, model = ?, trips = ?, state = ? WHERE id = ?",
            (time.time(), answer, model, trips, state, turn_id),
        )

    def set_timings(self, turn_id: int, timings: dict[str, Any]) -> None:
        """Per-stage timings of the turn (plan 2669-2670), as JSON in ``turns.timings``."""
        self._db().execute("UPDATE turns SET timings = ? WHERE id = ?", (json.dumps(timings), turn_id))

    def outcomes(self, turn_id: int) -> list[ToolOutcome]:
        """The turn's tool steps as policy recorded them (``actions`` rows), in order. A refused
        step (no outcome logged) counts as not ok.

        shortcut: an MCP row carries the server in ``app`` only once integrations-mcp sets
        ``app=server`` on its actions (requests/capture.md); until then the server is the part
        of the logged summary before ":" ("plane: create_issue"). Drop that fallback then."""
        rows = (
            self._db()
            .execute("SELECT tool, app, category, ok, summary FROM actions WHERE turn_id = ? ORDER BY id", (turn_id,))
            .fetchall()
        )
        out: list[ToolOutcome] = []
        for r in rows:
            server: str | None = None
            if r["tool"] == "mcp":
                head, colon, _ = str(r["summary"]).partition(":")
                server = r["app"] or (head.strip() if colon else None) or None
            out.append(ToolOutcome(r["tool"], server, Category(r["category"]), bool(r["ok"])))
        return out

    def get(self, turn_id: int) -> sqlite3.Row | None:
        return self._db().execute("SELECT * FROM turns WHERE id = ?", (turn_id,)).fetchone()

    def recent(self, *, since: float, limit: int = 5) -> list[tuple[str, str]]:
        """(request, answer) of the last finished turns since ``since``, oldest first."""
        rows = (
            self._db()
            .execute(
                "SELECT request, answer FROM turns WHERE started >= ? AND state != 'running' ORDER BY id DESC LIMIT ?",
                (since, limit),
            )
            .fetchall()
        )
        return [(r["request"], r["answer"] or "") for r in reversed(rows)]

    def count_since(self, since: float) -> int:
        return int(self._db().execute("SELECT COUNT(*) FROM turns WHERE started >= ?", (since,)).fetchone()[0])

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None
