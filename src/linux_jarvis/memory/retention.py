"""How long data stays (plan 2405-2418, 952).

Memory, recipes and rules stay until the user deletes them. Requests, actions and
offers go after ``privacy.keep_conversations_days`` (30 by default); so do the
transcripts that were not saved and the memory change log. Two kinds of file copy of
that text go by the same date: the migration backups of jarvis.db (``jarvis.db.v<N>-*.bak``,
``jarvis.db.from-*.bak``) and Claude Code's saved conversations for Jarvis's own folder
(``~/.claude/projects/<folder>/``). So do the long tool outputs in ``state/outputs/``
(window text, transcripts, command output); the window pictures there go after a day.
Forgetting an item also deletes the copies that hold it (``drop_copies``).
Owner: memory (K07).
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
from collections.abc import Iterator
from pathlib import Path

from linux_jarvis.core.adapter import work_dir
from linux_jarvis.memory.changes import ChangeLog
from linux_jarvis.paths import Paths

DEFAULT_DAYS = 30
EVERY = 6 * 3600  # seconds between two purges while the daemon runs
#: Window pictures (``look`` with image) are only needed while the request runs.
IMAGE_DAYS = 1
IMAGES = (".png", ".jpg", ".jpeg")


def purge(
    conn: sqlite3.Connection, changes: ChangeLog | None = None, *, days: int = DEFAULT_DAYS, now: float | None = None
) -> dict[str, int]:
    """Delete what is older than ``days``. Returns rows removed per table."""
    cutoff = (now or time.time()) - days * 86400
    out: dict[str, int] = {}
    conn.execute("BEGIN")
    try:
        # actions go with their turn (ON DELETE CASCADE); orphans by their own date.
        out["turns"] = conn.execute("DELETE FROM turns WHERE COALESCE(ended, started) < ?", (cutoff,)).rowcount
        out["actions"] = conn.execute("DELETE FROM actions WHERE at < ?", (cutoff,)).rowcount
        out["offers"] = conn.execute("DELETE FROM offers WHERE at < ?", (cutoff,)).rowcount
        out["captures"] = conn.execute(
            "DELETE FROM captures WHERE saved_to IS NULL AND COALESCE(ended, started) < ?", (cutoff,)
        ).rowcount
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    if changes is not None:
        out["changes"] = changes.prune(now, days)
    return out


def backups(paths: Paths) -> list[Path]:
    """The copies of jarvis.db: before a migration (memory/db.py) and before an update's
    rollback (setup/update.py)."""
    db = paths.db_file
    return sorted({*db.parent.glob(f"{db.name}.v*.bak*"), *db.parent.glob(f"{db.name}.from-*.bak*")})


def transcripts_dir(paths: Paths) -> Path:
    """Where Claude Code saves the conversations it had in Jarvis's folder.

    shortcut: Claude Code names the folder after the path with every other character
    than a letter or digit turned into "-"; paths over 200 characters get a hash we do
    not compute. Evolve when Jarvis's state folder can be that long."""
    return Path.home() / ".claude" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(work_dir(paths)))


def _transcripts(paths: Paths) -> Iterator[Path]:
    root = transcripts_dir(paths)
    if root.is_dir():
        yield from (p for p in root.rglob("*") if p.is_file() and not p.is_symlink())


def _outputs(paths: Paths) -> Iterator[Path]:
    root = paths.outputs_dir
    if root.is_dir():
        yield from (p for p in root.iterdir() if p.is_file() and not p.is_symlink())


def expire_files(paths: Paths, *, days: int = DEFAULT_DAYS, now: float | None = None) -> dict[str, int]:
    """Delete the backups, saved conversations and tool outputs last written before
    ``days`` ago (window pictures before ``IMAGE_DAYS``)."""
    now = now or time.time()
    cutoff = now - days * 86400
    out = {"backups": 0, "transcripts": 0, "outputs": 0}
    for key, files in (
        ("backups", backups(paths)),
        ("transcripts", list(_transcripts(paths))),
        ("outputs", list(_outputs(paths))),
    ):
        for p in files:
            limit = now - min(days, IMAGE_DAYS) * 86400 if p.suffix.lower() in IMAGES else cutoff
            try:
                if p.stat().st_mtime < limit:
                    p.unlink()
                    out[key] += 1
            except FileNotFoundError:
                pass
    return out


def _backup_holds(path: Path, item_id: str, body: str) -> bool:
    """True when the backup holds the item or text quoting it (or cannot be read)."""
    try:
        # immutable: no lock and no -wal/-shm files next to the backup
        conn = sqlite3.connect(f"{path.as_uri()}?mode=ro&immutable=1", uri=True)
    except sqlite3.Error:
        return True
    try:
        row = conn.execute(
            "SELECT 1 FROM memories WHERE id = ? OR instr(body, ?) > 0"
            " UNION ALL SELECT 1 FROM turns WHERE instr(request, ?) > 0 OR instr(COALESCE(answer, ''), ?) > 0"
            " UNION ALL SELECT 1 FROM actions WHERE instr(summary, ?) > 0 OR instr(COALESCE(undo, ''), ?) > 0"
            " LIMIT 1",
            (item_id, body, body, body, body, body),
        ).fetchone()
        return row is not None
    except sqlite3.Error:
        return True  # a backup we cannot check cannot be restored either
    finally:
        conn.close()


def drop_copies(paths: Paths, item_id: str, body: str) -> dict[str, int]:
    """Forgetting (M1): delete the jarvis.db backups, the saved Claude conversations and
    the tool outputs that hold the item. A conversation file goes whole: it also holds the
    request and the answer that put the item in memory, in words we cannot match."""
    out = {"backups": 0, "transcripts": 0, "outputs": 0}
    for p in backups(paths):
        if _backup_holds(p, item_id, body):
            p.unlink(missing_ok=True)
            out["backups"] += 1
    needles = [n.encode() for n in {body, json.dumps(body, ensure_ascii=False)[1:-1]}]
    for key, files in (("transcripts", list(_transcripts(paths))), ("outputs", list(_outputs(paths)))):
        for p in files:
            if p.suffix.lower() in IMAGES:
                continue  # pictures cannot be searched; they go after IMAGE_DAYS
            try:
                data = p.read_bytes()
            except OSError:
                continue
            if any(n in data for n in needles):
                p.unlink(missing_ok=True)
                out[key] += 1
    return out
