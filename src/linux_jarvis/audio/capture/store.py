"""Transcripts in jarvis.db (``captures``, ``capture_lines``) and their retention:
unsaved transcripts 30 days (plan 2413). The connection is opened lazily, so it belongs
to the thread that first uses it (the audio thread)."""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path

from linux_jarvis.audio.api import TranscriptLine
from linux_jarvis.memory import db

TRANSCRIPT_DAYS = 30


class CaptureStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._conn: sqlite3.Connection | None = None

    @property
    def conn(self) -> sqlite3.Connection:
        if self._conn is None:
            self._conn = db.connect(self.path)
        return self._conn

    def open_capture(self, app: str, title: str, started: float) -> int:
        cur = self.conn.execute("INSERT INTO captures(app, title, started) VALUES (?, ?, ?)", (app, title, started))
        return int(cur.lastrowid or 0)

    def add_line(self, capture_id: int, line: TranscriptLine) -> None:
        self.conn.execute(
            "INSERT INTO capture_lines(capture_id, at, speaker, text) VALUES (?, ?, ?, ?)",
            (capture_id, line.at, line.speaker, line.text),
        )

    def close_capture(self, capture_id: int, ended: float) -> None:
        self.conn.execute("UPDATE captures SET ended = ? WHERE id = ?", (ended, capture_id))

    def mark_saved(self, capture_id: int, where: str) -> None:
        self.conn.execute("UPDATE captures SET saved_to = ? WHERE id = ?", (where, capture_id))

    def lines(self, capture_id: int, last: int | None = None) -> list[TranscriptLine]:
        rows = self.conn.execute(
            "SELECT at, speaker, text FROM capture_lines WHERE capture_id = ? ORDER BY at, rowid", (capture_id,)
        ).fetchall()
        out = [TranscriptLine(r["at"], r["text"], r["speaker"]) for r in rows]
        return out[-last:] if last else out

    def purge(self, now: float | None = None, days: int = TRANSCRIPT_DAYS) -> int:
        """Delete transcripts never saved elsewhere, older than ``days``."""
        cutoff = (now or time.time()) - days * 86400
        cur = self.conn.execute(
            "DELETE FROM captures WHERE saved_to IS NULL AND COALESCE(ended, started) < ?", (cutoff,)
        )
        return cur.rowcount

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None
