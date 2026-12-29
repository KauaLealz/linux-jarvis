"""The SQLite index over the memory files (plan 2333-2339, 2366-2375).

The ``memories`` table and its FTS5 twin (``unicode61 remove_diacritics 2``, kept in
sync by the triggers in schema.sql) are only an index: ``sync_file`` and ``rebuild``
recreate them from the files at any time. Search mixes the FTS rank with how recent
and how useful an item is.
Owner: memory (K07).
"""

from __future__ import annotations

import math
import sqlite3
import time
from collections.abc import Iterable
from dataclasses import dataclass

from linux_jarvis.memory import keywords as kw
from linux_jarvis.memory.files import Entry, MemoryFiles

#: bm25 weights per FTS column: about, body, keywords.
_WEIGHTS = (2.0, 1.0, 1.5)
CANDIDATES = 60
#: A word matching more items than this is "common" (see ``Index.search``).
COMMON = 2000
#: Rows written or deleted by one rebuild above which the FTS index is merged.
OPTIMIZE_AFTER = 1000
#: Text rank of a common-only search (bm25-like scale): items with every word, with any.
COMMON_ALL = 3.0
COMMON_ANY = 1.0


@dataclass(frozen=True)
class Hit:
    entry: Entry
    score: float
    rank: float  # FTS rank (higher is better)
    uses: int


def _row_entry(row: sqlite3.Row) -> Entry:
    return Entry(
        id=row["id"],
        kind=row["kind"],
        body=row["body"],
        path=row["path"],
        about=row["about"],
        created=row["created"],
        updated=row["updated"],
        source=row["source"],
        keywords=tuple(row["keywords"].split()) if row["keywords"] else (),
    )


def score(rank: float, updated: float, uses: int, now: float) -> float:
    """FTS rank + recency + usefulness, each mapped to 0..1 (text weighs most)."""
    text = rank / (rank + 5.0) if rank > 0 else 0.0
    age_days = max(0.0, now - updated) / 86400
    recency = math.exp(-age_days / 90)
    useful = min(1.0, math.log1p(max(uses, 0)) / math.log1p(20))
    return text + 0.25 * recency + 0.15 * useful


class Index:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn  # migration 0002 indexes memories (kind, about) for the reads by kind

    # ------------------------------------------------------------------ writing

    def upsert(self, e: Entry) -> None:
        words = " ".join(kw.keywords(e.body, e.about, list(e.keywords)))
        self.conn.execute(
            "INSERT INTO memories (id, kind, about, body, keywords, path, source, created, updated)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT(id) DO UPDATE SET kind=excluded.kind, about=excluded.about, body=excluded.body,"
            " keywords=excluded.keywords, path=excluded.path, source=excluded.source, created=excluded.created,"
            " updated=excluded.updated",
            (e.id, e.kind, e.about, e.body, words, e.path, e.source, e.created, e.updated),
        )

    def delete(self, item_id: str) -> None:
        self.conn.execute("DELETE FROM memories WHERE id = ?", (item_id,))

    def sync_file(self, rel: str, entries: Iterable[Entry]) -> tuple[int, int]:
        """Make the index match one file. Returns (written, deleted)."""
        current = {
            r["id"]: r
            for r in self.conn.execute(
                "SELECT id, kind, about, body, path, source, created, updated, keywords FROM memories WHERE path = ?",
                (rel,),
            )
        }
        written = deleted = 0
        self.conn.execute("BEGIN")
        try:
            keep: set[str] = set()
            for e in entries:
                keep.add(e.id)
                row = current.get(e.id)
                if row is not None and _same(row, e):
                    continue
                self.upsert(e)
                written += 1
            for item_id in set(current) - keep:
                self.delete(item_id)
                deleted += 1
            self.conn.execute("COMMIT")
        except BaseException:
            self.conn.execute("ROLLBACK")
            raise
        return written, deleted

    def rebuild(self, files: MemoryFiles) -> dict[str, int]:
        """Index every file; drop rows whose file is gone. Safe to run any time."""
        stats = {"files": 0, "items": 0, "written": 0, "deleted": 0}
        all_entries = files.all_entries()
        for rel, entries in all_entries.items():
            w, d = self.sync_file(rel, entries)
            stats["files"] += 1
            stats["items"] += len(entries)
            stats["written"] += w
            stats["deleted"] += d
        paths = [r[0] for r in self.conn.execute("SELECT DISTINCT path FROM memories")]
        for rel in paths:
            if rel not in all_entries:
                stats["deleted"] += self.sync_file(rel, [])[1]
        if stats["written"] + stats["deleted"] > OPTIMIZE_AFTER:
            # Many rows replaced leave the FTS index in many segments: searches slow down
            # (measured: 9 ms -> 27 ms median at 50k after three full rewrites).
            self.conn.execute("INSERT INTO memories_fts(memories_fts) VALUES ('optimize')")
        return stats

    def touch(self, ids: Iterable[str], now: float | None = None) -> None:
        now = now or time.time()
        self.conn.executemany(
            "UPDATE memories SET uses = uses + 1, last_used = ? WHERE id = ?", [(now, i) for i in ids]
        )

    # ------------------------------------------------------------------ reading

    def get(self, item_id: str) -> Entry | None:
        row = self.conn.execute("SELECT * FROM memories WHERE id = ?", (item_id,)).fetchone()
        return _row_entry(row) if row else None

    def by_kind(self, kind: str, about: str | None = None) -> list[Entry]:
        if about is None:
            rows = self.conn.execute("SELECT * FROM memories WHERE kind = ? ORDER BY created", (kind,))
        else:
            rows = self.conn.execute(
                "SELECT * FROM memories WHERE kind = ? AND about = ? COLLATE NOCASE ORDER BY created", (kind, about)
            )
        return [_row_entry(r) for r in rows]

    def listing(self, kind: str | None = None, limit: int = 500, offset: int = 0) -> list[Entry]:
        if kind:
            rows = self.conn.execute(
                "SELECT * FROM memories WHERE kind = ? ORDER BY updated DESC LIMIT ? OFFSET ?", (kind, limit, offset)
            )
        else:
            rows = self.conn.execute(
                "SELECT * FROM memories WHERE kind != 'journal' ORDER BY updated DESC LIMIT ? OFFSET ?",
                (limit, offset),
            )
        return [_row_entry(r) for r in rows]

    def count(self) -> dict[str, int]:
        return {r[0]: r[1] for r in self.conn.execute("SELECT kind, COUNT(*) FROM memories GROUP BY kind")}

    def search(
        self,
        groups: list[list[str]],
        *,
        kinds: Iterable[str] | None = None,
        exclude: Iterable[str] = (),
        limit: int = 6,
        now: float | None = None,
    ) -> list[Hit]:
        """Items matching the search terms (``keywords.fts_groups``), best first by ``score``.

        bm25 reads the whole posting list of every word it ranks, so on a large memory
        the search stays bounded: words that match more than ``COMMON`` items are left
        out when a rarer word is there (they barely move bm25 anyway). When every word
        is common, bm25 would not tell the items apart either: the newest items with
        all the words come first, then the newest with any, and recency and usefulness
        order them.

        shortcut: "common" is decided per search with a capped COUNT per word (about
        1 ms each at 50k items), and common-only searches use a fixed text rank
        (``COMMON_ALL``/``COMMON_ANY``) instead of bm25. Evolve to the fts5vocab document
        counts, or a prefix index in schema.sql (prefix='3'), if searches grow.
        """
        counted = [(g, self._count(kw.fts_expr([g]))) for g in groups if g]
        groups = [g for g, n in counted if n]  # words found nowhere change nothing
        if not groups:
            return []
        now = now or time.time()
        want = max(CANDIDATES, limit * 4)
        rare = [g for g, n in counted if 0 < n <= COMMON]
        if rare:
            rows = [(r, -r["r"]) for r in self._query(kw.fts_expr(rare), kinds, exclude, want)]
        else:
            rows = []
            if len(groups) > 1:
                rows = [
                    (r, COMMON_ALL)
                    for r in self._query(kw.fts_expr(groups, every=True), kinds, exclude, want, newest=True)
                ]
            if len(rows) < limit:
                seen = {r["id"] for r, _ in rows}
                anyw = self._query(kw.fts_expr(groups), kinds, exclude, want, newest=True)
                rows += [(r, COMMON_ANY) for r in anyw if r["id"] not in seen]
        hits = [
            Hit(_row_entry(r), score(rank, r["updated"], r["uses"] or 0, now), rank, r["uses"] or 0) for r, rank in rows
        ]
        hits.sort(key=lambda h: h.score, reverse=True)
        return hits[:limit]

    def _count(self, expr: str) -> int:
        try:
            row = self.conn.execute(
                "SELECT count(*) FROM (SELECT rowid FROM memories_fts WHERE memories_fts MATCH ? LIMIT ?)",
                (expr, COMMON + 1),
            ).fetchone()
        except sqlite3.OperationalError:
            return 0
        return int(row[0])

    def _query(
        self, expr: str, kinds: Iterable[str] | None, exclude: Iterable[str], want: int, *, newest: bool = False
    ) -> list[sqlite3.Row]:
        """Rows matching ``expr``: best bm25 first, or the newest first (``newest``, no bm25)."""
        if newest:
            sql = (
                "SELECT m.* FROM memories_fts JOIN memories m ON m.rowid = memories_fts.rowid"
                " WHERE memories_fts MATCH ?"
            )
            params: list[object] = [expr]
        else:
            sql = (
                "SELECT m.*, bm25(memories_fts, ?, ?, ?) AS r FROM memories_fts"
                " JOIN memories m ON m.rowid = memories_fts.rowid WHERE memories_fts MATCH ?"
            )
            params = [*_WEIGHTS, expr]
        kinds = list(kinds or [])
        exclude = list(exclude)
        if kinds:
            sql += f" AND m.kind IN ({','.join('?' * len(kinds))})"
            params += kinds
        if exclude:
            sql += f" AND m.kind NOT IN ({','.join('?' * len(exclude))})"
            params += exclude
        sql += " ORDER BY memories_fts.rowid DESC LIMIT ?" if newest else " ORDER BY r LIMIT ?"
        params.append(want)
        try:
            return self.conn.execute(sql, params).fetchall()
        except sqlite3.OperationalError:  # a malformed expression from a hand-edited query
            return []


def _same(row: sqlite3.Row, e: Entry) -> bool:
    return (
        row["kind"] == e.kind
        and row["about"] == e.about
        and row["body"] == e.body
        and row["source"] == e.source
        # The files keep dates to the minute; the index keeps the exact time of our writes.
        and abs((row["created"] or 0) - e.created) < 60
        and abs((row["updated"] or 0) - e.updated) < 60
        and (
            # The stored keywords are ``keywords(body, about, extra)``, which is idempotent:
            # when the file carries exactly those, recomputing gives the same (fast path).
            (bool(e.keywords) and row["keywords"] == " ".join(e.keywords))
            or row["keywords"] == " ".join(kw.keywords(e.body, e.about, list(e.keywords)))
        )
    )
