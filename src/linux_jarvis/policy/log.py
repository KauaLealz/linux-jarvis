"""The action log: every action with its decision and who decided (P6, I4).

Rows go to the ``actions`` table of jarvis.db; ``jarvis log`` shows the last lines
(requests, actions, questions, offers), ``jarvis log -f`` follows live. Summaries are
filtered before they are stored: the log never keeps a secret value (plan 2593-2596).
Rows older than 30 days are purged (plan 2400-2410). Line format, plan 515-523::

    14:02   you       “send today's report to Ana”
    14:02   read      firefox, “Inbox - Gmail”
    14:02   asked     send to ana.souza@example.com    you: yes
    14:02   did       sent the e-mail    no undo

Owner: policy (K04).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
import shutil
import sqlite3
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from linux_jarvis import errors
from linux_jarvis.i18n import t
from linux_jarvis.memory import db
from linux_jarvis.policy import text as _text  # noqa: F401 - registers the strings
from linux_jarvis.policy.types import Category, Decision

RETENTION_DAYS = 30
HISTORY_LINES = 50
SUMMARY_MAX = 200

# shortcut: regex filter for when the vault's secret filter (K14) is not running; it
# catches codes, card/document numbers and key=value secrets, not every password. Evolve
# by always going through backends.secrets once integrations.vault ships.
_SECRET_KV = re.compile(r"(?i)\b(password|passwd|senha|token|secret|api[_-]?key|pin|otp|code)\b(\s*[:=]\s*)(\S+)")
_LONG_TOKEN = re.compile(r"\b[A-Za-z0-9_\-]{24,}\b")
# Dates and times are kept ("remind at 2026-12-29T15:00", "29.12.2026"): the date
# alternative is tried first at each position, so its digits never reach the mask.
_DATE = r"\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?)?|\d{1,2}[./-]\d{1,2}[./-]\d{4}"
_DIGITS = re.compile(rf"(?<!\d)(?P<date>{_DATE})(?!\d)|\b(?:\d[ .\-]?){{6,}}\d?\b")
MASK = "•••"
POLICY_TOOLS = ("undo", "mode", "apps")  # rows written by policy itself, not by a tool


def fallback_redact(text: str) -> str:
    text = _SECRET_KV.sub(lambda m: f"{m.group(1)}{m.group(2)}{MASK}", text)
    text = _LONG_TOKEN.sub(MASK, text)
    return _DIGITS.sub(lambda m: m.group(0) if m.group("date") else MASK, text)


@dataclass(frozen=True)
class Row:
    id: int
    at: float
    tool: str
    app: str | None
    category: str
    decision: str
    decided_by: str
    summary: str
    undo: dict[str, Any] | None
    ok: bool | None


def _row(r: sqlite3.Row) -> Row:
    undo = None
    if r["undo"]:
        with contextlib.suppress(ValueError):
            undo = json.loads(r["undo"])
    return Row(
        r["id"],
        r["at"],
        r["tool"],
        r["app"],
        r["category"],
        r["decision"],
        r["decided_by"],
        r["summary"],
        undo,
        None if r["ok"] is None else bool(r["ok"]),
    )


def line(at: float, verb: str, text: str, answer: str = "") -> str:
    """One log line: time, verb (translated), text and the user's answer."""
    stamp = time.strftime("%H:%M", time.localtime(at))
    out = f"{stamp}   {t(f'policy.verb.{verb}'):<9} {text}"
    return f"{out}    {answer}" if answer else out


def answer_text(value: str, timed_out: bool = False) -> str:
    if timed_out:
        return t("policy.answer.none")
    return t("policy.answer.you", value=t(f"policy.value.{value}"))


def action_line(row: Row, *, proactive: bool = False) -> str:
    """The line of a stored action (history and live)."""
    answer = ""
    if row.decided_by == "user" and row.decision == Decision.REFUSED:
        return line(row.at, "asked", row.summary, answer_text("no"))
    if row.decided_by == "user:cancel":  # the auto-mode countdown, cancelled
        return line(row.at, "asked", row.summary, answer_text("cancel"))
    if row.decided_by == "timeout":
        return line(row.at, "asked", row.summary, answer_text("no", timed_out=True))
    if row.decision in (Decision.REFUSED, Decision.USER_ONLY):
        return line(row.at, "refused", row.summary, by_text(row.decided_by))
    if row.decision == Decision.ASKED:
        answer = answer_text("yes")
    elif row.decision == Decision.COUNTDOWN:
        answer = t("policy.answer.countdown")
    if row.ok is False:
        return line(row.at, "failed", row.summary, answer)
    if row.ok and row.undo is None and row.category == Category.SEND_CHANGE and row.tool not in POLICY_TOOLS:
        answer = f"{answer}    {t('policy.no_undo')}" if answer else t("policy.no_undo")
    if row.tool == "undo":
        verb = "undid"
    elif row.category == Category.READ:
        verb = "looked" if proactive or row.decided_by == "proactive" else "read"
    else:
        verb = "did"
    return line(row.at, verb, row.summary, answer)


def by_text(decided_by: str) -> str:
    kind, _, rest = decided_by.partition(":")
    key = f"policy.by.{kind}"
    text = t(key, detail=rest)
    return decided_by if text == key else text


def sweep(undo_dir: Path, before: float) -> int:
    """Remove the entries of ``undo_dir`` created before ``before`` (epoch). Shell makes
    one folder per action there; ``copy2`` keeps the file's old mtime, so the creation is
    read from the later of mtime and ctime. Symlinks are removed, never followed."""
    removed = 0
    try:
        entries = list(undo_dir.iterdir())
    except OSError:
        return 0
    for entry in entries:
        try:
            st = entry.lstat()
            if max(st.st_mtime, st.st_ctime) >= before:
                continue
            if entry.is_dir() and not entry.is_symlink():
                shutil.rmtree(entry)
            else:
                entry.unlink()
            removed += 1
        except OSError:
            continue  # gone already or not ours to remove: the next purge tries again
    return removed


class ActionLog:
    """The actions table plus live subscribers. Core loop only."""

    def __init__(self, path: Path, *, clock: Callable[[], float] = time.time) -> None:
        self.path = path
        self.clock = clock
        self._conn: sqlite3.Connection | None = None
        self._subscribers: set[asyncio.Queue[str]] = set()

    @property
    def conn(self) -> sqlite3.Connection:
        if self._conn is None:
            self._conn = db.connect(self.path)
        return self._conn

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    # ----------------------------------------------------------------- writing

    def insert(
        self,
        *,
        turn_id: int | None,
        tool: str,
        app: str | None,
        category: Category,
        decision: Decision,
        decided_by: str,
        summary: str,
        undo: Mapping[str, Any] | None,
        ok: bool | None,
    ) -> Row:
        at = self.clock()
        summary = summary.replace("\n", " ").strip()[:SUMMARY_MAX]
        undo_json = json.dumps(dict(undo), ensure_ascii=False, default=str) if undo else None
        try:
            cur = self.conn.execute(
                # turn_id must exist in turns (foreign key); requests outside core log without it.
                "INSERT INTO actions (turn_id, at, tool, app, category, decision, decided_by, summary, undo, ok) "
                "VALUES ((SELECT id FROM turns WHERE id = ?), ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    turn_id,
                    at,
                    tool,
                    app,
                    category.value,
                    decision.value,
                    decided_by,
                    summary,
                    undo_json,
                    None if ok is None else int(ok),
                ),
            )
        except sqlite3.OperationalError as exc:
            if exc.sqlite_errorcode & 0xFF == sqlite3.SQLITE_FULL:  # failure row "Disco cheio" (plan 2619-2684)
                raise errors.JarvisError(
                    t("policy.error.disk_full.what"), t("policy.error.disk_full.fix"), code="disk_full"
                ) from exc
            raise
        row_id = cur.lastrowid
        assert row_id is not None
        return Row(
            row_id, at, tool, app, category.value, decision.value, decided_by, summary, dict(undo or {}) or None, ok
        )

    def purge(self, days: int = RETENTION_DAYS, *, undo_dir: Path | None = None) -> int:
        """Drop rows older than ``days``; with ``undo_dir``, also the undo copies made
        before then (a copy keeps the user's file contents, so it goes with its row)."""
        before = self.clock() - days * 86400
        cur = self.conn.execute("DELETE FROM actions WHERE at < ?", (before,))
        if undo_dir is not None:
            sweep(undo_dir, before)
        return cur.rowcount

    # ----------------------------------------------------------------- reading

    def refused_today(self) -> int:
        start = time.mktime((*time.localtime(self.clock())[:3], 0, 0, 0, 0, 0, -1))
        row = self.conn.execute(
            "SELECT COUNT(*) FROM actions WHERE at >= ? AND decision IN ('refused', 'user_only')", (start,)
        ).fetchone()
        return int(row[0])

    def get(self, row_id: int) -> Row | None:
        r = self.conn.execute("SELECT * FROM actions WHERE id = ?", (row_id,)).fetchone()
        return _row(r) if r else None

    def last_undoable(self) -> Row | None:
        """The last action that changed something and was not undone yet."""
        r = self.conn.execute(
            "SELECT * FROM actions WHERE ok = 1 AND tool NOT IN ('undo', 'mode', 'apps') "
            "AND category NOT IN ('read', 'open') "
            "AND json_extract(undo, '$.undoing') IS NULL "  # a step of an undo already done
            "AND id NOT IN (SELECT CAST(json_extract(undo, '$.undid') AS INTEGER) FROM actions "
            "WHERE tool = 'undo' AND ok = 1 AND undo IS NOT NULL) ORDER BY id DESC LIMIT 1"
        ).fetchone()
        return _row(r) if r else None

    def history(self, limit: int = HISTORY_LINES) -> list[str]:
        """The last lines: requests, actions and offers, oldest first."""
        entries: list[tuple[float, int, str]] = []
        for r in self.conn.execute("SELECT * FROM actions ORDER BY at DESC LIMIT ?", (limit,)):
            row = _row(r)
            entries.append((row.at, row.id, action_line(row)))
        for r in self.conn.execute(
            "SELECT started, request, origin FROM turns ORDER BY started DESC LIMIT ?", (limit,)
        ):
            who = "reminder" if r["origin"] == "schedule" else "you"  # a reminder runs with nobody asking then
            entries.append((r["started"], 0, line(r["started"], who, f"“{r['request']}”")))
        for r in self.conn.execute("SELECT at, text, reply FROM offers ORDER BY at DESC LIMIT ?", (limit,)):
            answer = answer_text(r["reply"]) if r["reply"] else ""
            entries.append((r["at"], 0, line(r["at"], "suggested", r["text"], answer)))
        entries.sort(key=lambda e: (e[0], e[1]))
        return [e[2] for e in entries[-limit:]]

    # ----------------------------------------------------------------- live

    def publish(self, text: str) -> None:
        for queue in list(self._subscribers):
            with contextlib.suppress(asyncio.QueueFull):
                queue.put_nowait(text)

    def subscribe(self) -> asyncio.Queue[str]:
        queue: asyncio.Queue[str] = asyncio.Queue(maxsize=1000)
        self._subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue[str]) -> None:
        self._subscribers.discard(queue)
