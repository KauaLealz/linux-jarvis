from __future__ import annotations

import sqlite3
import stat
import time
from pathlib import Path

import pytest

from linux_jarvis import errors
from linux_jarvis.memory import db

TABLES = {"turns", "actions", "memories", "memories_fts", "offers", "captures", "capture_lines", "recipe_runs"}


def tables(conn: sqlite3.Connection) -> set[str]:
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type IN ('table')")}


def test_fresh_database_gets_the_plan_schema(tmp_path: Path) -> None:
    path = tmp_path / "jarvis.db"
    conn = db.connect(path)
    assert tables(conn) >= TABLES
    assert db.current_version(conn) == db.LATEST == len(db.migrations())
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert not list(tmp_path.glob("*.bak"))  # nothing to back up on a new file


def test_checks_reject_bad_values(tmp_path: Path) -> None:
    conn = db.connect(tmp_path / "jarvis.db")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO turns (started, origin, request, state) VALUES (1, 'radio', 'x', 'done')")
    conn.execute("INSERT INTO turns (id, started, origin, request, state) VALUES (1, 1, 'cli', 'x', 'done')")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO actions (turn_id, at, tool, category, decision, decided_by, summary)"
            " VALUES (1, 1, 'run', 'read', 'maybe', 'stub', 's')"
        )


def test_fts_triggers_keep_the_index_in_sync_without_accents(tmp_path: Path) -> None:
    conn = db.connect(tmp_path / "jarvis.db")
    now = time.time()
    conn.execute(
        "INSERT INTO memories (id, kind, about, body, keywords, path, source, created, updated)"
        " VALUES ('m1', 'fact', 'Ana', 'Ana Souza é designer do projeto site', 'designer', 'facts.md', 'cli', ?, ?)",
        (now, now),
    )

    def search(q: str) -> list[str]:
        sql = "SELECT m.id FROM memories_fts f JOIN memories m ON m.rowid = f.rowid WHERE memories_fts MATCH ?"
        return [r[0] for r in conn.execute(sql, (q,))]

    assert search("designer") == ["m1"]
    assert search("e") == ["m1"]  # "é" matches "e": remove_diacritics
    conn.execute("UPDATE memories SET body = 'Ana mudou para o time de dados' WHERE id = 'm1'")
    assert search("designer") == ["m1"]  # still in keywords
    assert search("dados") == ["m1"]
    conn.execute("DELETE FROM memories WHERE id = 'm1'")
    assert search("dados") == []


def test_reopening_does_not_migrate_again(tmp_path: Path) -> None:
    path = tmp_path / "jarvis.db"
    db.connect(path).close()
    conn = db.connect(path)
    assert conn.execute("SELECT COUNT(*) FROM schema_version").fetchone()[0] == db.LATEST
    assert not list(tmp_path.glob("*.bak"))


def test_a_new_migration_backs_up_first(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "jarvis.db"
    conn = db.connect(path)
    conn.execute("INSERT INTO offers (at, kind, text) VALUES (1, 'error', 'keep me')")
    conn.close()
    base = db.migrations()
    new = len(base) + 1
    extra = db.Migration(new, f"{new:04d}_add_note.sql", "ALTER TABLE offers ADD COLUMN note TEXT;")
    monkeypatch.setattr(db, "migrations", lambda: [*base, extra])
    monkeypatch.setattr(db, "LATEST", new)
    conn = db.connect(path)
    assert db.current_version(conn) == new
    backups = list(tmp_path.glob(f"jarvis.db.v{len(base)}-*.bak"))
    assert len(backups) == 1
    old = sqlite3.connect(backups[0])
    assert old.execute("SELECT text FROM offers").fetchone()[0] == "keep me"
    assert "note" not in {r[1] for r in old.execute("PRAGMA table_info(offers)")}


def test_a_failing_migration_rolls_back(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "jarvis.db"
    db.connect(path).close()
    base = db.migrations()
    bad = db.Migration(len(base) + 1, "9999_bad.sql", "CREATE TABLE t (x);\nTHIS IS NOT SQL;")
    monkeypatch.setattr(db, "migrations", lambda: [*base, bad])
    monkeypatch.setattr(db, "LATEST", len(base) + 1)
    with pytest.raises(sqlite3.OperationalError):
        db.connect(path)
    conn = sqlite3.connect(path)
    assert db.current_version(conn) == len(base)
    assert "t" not in tables(conn)


def test_a_database_from_a_newer_version_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "jarvis.db"
    conn = db.connect(path)
    conn.execute("INSERT INTO schema_version (version, applied) VALUES (?, 0)", (db.LATEST + 1,))
    conn.close()
    with pytest.raises(errors.JarvisError) as caught:
        db.connect(path)
    assert caught.value.code == "newer_database" and f"{db.LATEST + 1} > {db.LATEST}" in caught.value.what


def test_migrations_add_the_kind_index_and_turn_timings(tmp_path: Path) -> None:
    conn = db.connect(tmp_path / "jarvis.db")
    indexes = {r[1] for r in conn.execute("PRAGMA index_list(memories)")}
    assert "memories_kind_about" in indexes
    assert "timings" in {r[1] for r in conn.execute("PRAGMA table_info(turns)")}


def test_statement_splitter_handles_triggers() -> None:
    sql = (Path(db.__file__).parent / "schema.sql").read_text()
    statements = db._statements(sql)
    assert sum(s.startswith("CREATE TRIGGER") for s in statements) == 3
    assert sum(s.startswith("CREATE TABLE") for s in statements) == 7
