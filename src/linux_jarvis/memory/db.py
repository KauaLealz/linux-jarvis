"""jarvis.db: open it, migrate it, back it up first (plan 2325-2368, 2796-2797).

Version 1 is ``schema.sql``. Later versions are files ``migrations/NNNN_name.sql``
(NNNN = the version they create, 0002 and up), applied in order inside one
transaction each. Before any migration of an existing database, a copy is written
next to it: ``jarvis.db.v<old>-<timestamp>.bak``.

The database is only an index: memory files are the source of truth and can rebuild
it. Reminders live in schedule.db (APScheduler), not here.

Owner: foundation (K02). Shared contract: schema changes are new migration files,
asked for in docs/dev/requests/ and added by foundation; never edit schema.sql.
"""

from __future__ import annotations

import re
import sqlite3
import time
from dataclasses import dataclass
from importlib import resources
from pathlib import Path

from linux_jarvis import errors

_MIGRATION_NAME = re.compile(r"^(\d{4})_[a-z0-9_]+\.sql$")


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    sql: str


def migrations() -> list[Migration]:
    """All known migrations, version 1 (schema.sql) first."""
    pkg = resources.files("linux_jarvis.memory")
    found = [Migration(1, "schema.sql", (pkg / "schema.sql").read_text(encoding="utf-8"))]
    mig_dir = pkg / "migrations"
    if mig_dir.is_dir():
        for entry in sorted(mig_dir.iterdir(), key=lambda e: e.name):
            m = _MIGRATION_NAME.match(entry.name)
            if m:
                found.append(Migration(int(m.group(1)), entry.name, entry.read_text(encoding="utf-8")))
    versions = [m.version for m in found]
    if versions != list(range(1, len(found) + 1)):
        raise RuntimeError(f"migration versions must be 1..n without gaps, got {versions}")
    return found


LATEST = len(migrations())


def current_version(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='schema_version'").fetchone()
    if row is None:
        return 0
    value = conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0]
    return int(value or 0)


def backup(conn: sqlite3.Connection, path: Path, version: int) -> Path:
    """Consistent copy with the SQLite backup API (works with WAL)."""
    target = path.with_name(f"{path.name}.v{version}-{time.strftime('%Y%m%d-%H%M%S')}.bak")
    n = 1
    while target.exists():
        target = target.with_name(f"{target.name}.{n}")
        n += 1
    dest = sqlite3.connect(target)
    try:
        conn.backup(dest)
    finally:
        dest.close()
    target.chmod(0o600)
    return target


def migrate(conn: sqlite3.Connection, path: Path | None = None) -> list[Path]:
    """Apply pending migrations. Returns the backup files written (if any).

    Refuses a database a newer version wrote (a rollback by hand): its schema may not
    match this code."""
    current = current_version(conn)
    if current > LATEST:
        raise errors.newer_database(current, LATEST)
    pending = [m for m in migrations() if m.version > current]
    if not pending:
        return []
    backups: list[Path] = []
    if path is not None and current > 0:
        backups.append(backup(conn, path, current))
    conn.execute("CREATE TABLE IF NOT EXISTS schema_version (version INTEGER PRIMARY KEY, applied REAL NOT NULL)")
    for mig in pending:
        try:
            conn.execute("BEGIN")
            # executescript would COMMIT first; run statements one by one in our transaction.
            for statement in _statements(mig.sql):
                conn.execute(statement)
            conn.execute("INSERT INTO schema_version (version, applied) VALUES (?, ?)", (mig.version, time.time()))
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
    return backups


def _statements(sql: str) -> list[str]:
    """Split a script into complete statements (handles triggers' inner semicolons)."""
    out: list[str] = []
    buf = ""
    for line in sql.splitlines(keepends=True):
        if not buf and (not line.strip() or line.lstrip().startswith("--")):
            continue  # comment lines between statements
        buf += line
        if sqlite3.complete_statement(buf):
            out.append(buf.strip())
            buf = ""
    if buf.strip():
        raise ValueError(f"incomplete SQL statement: {buf[:80]!r}")
    return out


def connect(path: Path) -> sqlite3.Connection:
    """Open jarvis.db (created with mode 0600), migrated to the latest version."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not path.exists():
        path.touch(mode=0o600)
    conn = sqlite3.connect(path, isolation_level=None, timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 5000")
    migrate(conn, path)
    return conn
