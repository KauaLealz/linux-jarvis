"""Memory review after a conversation, and the weekly summary (K26, M6; plan 1681, 3191-3206).

After a conversation ends and the PC is idle, a throwaway Claude session (Haiku, only
the memory tools, ``prompts/review.md``) reads the conversation, the actions and the
related memory items, and proposes edits. Edits come back either as memory tool
calls (the session has them) or as lines in the answer::

    add | fact | Ana | Ana prefers calls in the morning.
    update | f-3a9c1e | Ana is the design lead of the site project.
    forget | f-77aa01

Every applied edit is logged with origin "review", so the weekly summary lists it
with its undo number. The review reads conversation text that may come from someone
else, so it never adds, changes or removes a rule or a correction (plan 948-949;
``MemoryCore`` refuses them for source "review", tool calls included; a correction
proposed as an edit line is saved as a fact), every edit
passes both secret filters before it is written, and removals are not purged, so
they can be undone.
Owner: memory (K26).
"""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from linux_jarvis import errors
from linux_jarvis.i18n import t
from linux_jarvis.memory.changes import Change
from linux_jarvis.memory.store import REVIEW, USER_KINDS, MemoryCore

log = logging.getLogger(__name__)

#: The conversation is over after this long without a request (the conversation
#: session also restarts after 30 minutes stopped, plan 1679).
IDLE_AFTER = 30 * 60
#: With the screen locked, the PC is idle: review sooner.
IDLE_LOCKED = 2 * 60
WEEK = 7 * 86400
MAX_TURNS = 20
MAX_TEXT = 12000
#: Above this quota use, the review waits (plan 1727-1736: over 95% Claude is off-limits).
QUOTA_STOP = 95.0

EDIT_FORMAT = (
    "Apply your edits with the memory tools, or reply with one edit per line:\n"
    "add | kind | about | text   (kind: fact, profile, app)\n"
    "update | id | text\n"
    "forget | id\n"
    "Reply <quiet/> when nothing is worth saving."
)

_LINE = re.compile(r"^\s*[-*]?\s*(add|update|forget)\s*\|(.*)$", re.IGNORECASE)


@dataclass(frozen=True)
class Edit:
    op: str  # add, update, forget
    id: str = ""
    kind: str = ""
    about: str | None = None
    text: str = ""


def parse_edits(answer: str) -> list[Edit]:
    if "<quiet/>" in answer:
        return []
    edits: list[Edit] = []
    for line in answer.splitlines():
        m = _LINE.match(line)
        if not m:
            continue
        op = m.group(1).lower()
        parts = [p.strip() for p in m.group(2).split("|")]
        if op == "add" and len(parts) >= 3:
            kind, about, body = parts[0].lower(), parts[1], " | ".join(parts[2:])
            edits.append(Edit("add", kind=kind, about=about or None, text=body))
        elif op == "update" and len(parts) >= 2:
            edits.append(Edit("update", id=parts[0], text=" | ".join(parts[1:])))
        elif op == "forget" and parts and parts[0]:
            edits.append(Edit("forget", id=parts[0]))
    return edits


def pending_turns(conn: sqlite3.Connection, after: int, limit: int = MAX_TURNS) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT id, origin, request, answer, state FROM turns WHERE id > ? AND state != 'running' ORDER BY id LIMIT ?",
        (after, limit),
    ).fetchall()


def build_text(core: MemoryCore, turns: list[sqlite3.Row]) -> str:
    """Conversation + actions + related memory items, for the review session."""
    ids = [r["id"] for r in turns]
    marks = ",".join("?" * len(ids))  # only "?" placeholders are formatted into the SQL
    sql = f"SELECT turn_id, tool, summary, decision, ok FROM actions WHERE turn_id IN ({marks}) ORDER BY id"  # noqa: S608
    acts = core.conn.execute(sql, ids).fetchall()
    by_turn: dict[int, list[str]] = {}
    for a in acts:
        state = "refused" if a["decision"] in ("refused", "user_only") else ("ok" if a["ok"] else "failed")
        by_turn.setdefault(a["turn_id"], []).append(f"{a['tool']}: {a['summary']} ({state})")
    parts = ["Conversation:"]
    for r in turns:
        parts.append(f"[turn {r['id']}, {r['origin']}, {r['state']}] user: {r['request']}")
        if r["answer"]:
            parts.append(f"assistant: {r['answer']}")
        for line in by_turn.get(r["id"], []):
            parts.append(f"  action {line}")
    related = core.recall(" ".join(r["request"] for r in turns), limit=12, touch=False)
    parts.append("\nRelated memory items:")
    parts += [f"{e.id} [{e.kind}]{' about ' + e.about if e.about else ''}: {e.body}" for e in related] or ["(none)"]
    text = "\n".join(parts)
    if len(text) > MAX_TEXT:
        text = text[-MAX_TEXT:]
    return f"{text}\n\n{EDIT_FORMAT}"


def apply_edits(core: MemoryCore, edits: list[Edit]) -> tuple[int, list[str]]:
    """Apply the review's edits (on the memory thread). Returns (applied, skipped reasons).

    The caller already ran the vault's filter on the texts (``Reviewer.run_once``)."""
    applied, skipped = 0, []
    for e in edits:
        try:
            if e.op == "add":
                # The review reads text others may have written, and a correction is read
                # as a rule, which needs the user's yes (plan 948-949, 1894-1896): it is
                # kept as a fact, information the user sees in the weekly summary.
                kind = "fact" if e.kind == "correction" else e.kind
                if kind in USER_KINDS or kind not in ("fact", "profile", "app"):
                    skipped.append(f"add {e.kind}: the review never writes rules or corrections")
                    continue
                core.remember(e.text, kind=kind, about=e.about, source=REVIEW)
            elif e.op == "update":
                core.edit(e.id, e.text, source=REVIEW)
            elif e.op == "forget" and core.forget(e.id, purge=False, source=REVIEW) is None:
                skipped.append(f"forget {e.id}: no such item")
                continue
            applied += 1
        except errors.JarvisError as exc:
            skipped.append(f"{e.op} {e.id or e.kind}: {exc.what}")
    return applied, skipped


def vetted(memory: Any, edits: list[Edit]) -> tuple[list[Edit], list[str]]:
    """Edits whose text passes both secret filters (``MemoryService.check``, core loop)."""
    keep: list[Edit] = []
    skipped: list[str] = []
    for e in edits:
        try:
            memory.check(e.text, e.about)
        except errors.JarvisError as exc:
            skipped.append(f"{e.op} {e.id or e.kind}: {exc.what}")
            continue
        keep.append(e)
    return keep, skipped


def weekly_text(changes: list[tuple[Change, bool]]) -> str:
    """One line per change of the week, with its number for undo."""
    lines = [t("memory.weekly", n=len(changes))]
    for c, undone in changes:
        entry = c.after or c.before
        what = t(f"memory.change.{c.op}")
        about = f" ({entry.about})" if entry and entry.about else ""
        body = entry.body if entry else c.id
        mark = f" [{t('memory.change.undone')}]" if undone else ""
        lines.append(f"#{c.n} {what} {c.kind}{about}: {body} — {c.source}{mark}")
    return "\n".join(lines)


class ReviewState:
    """``$state/memory/review.json``: the last reviewed turn and the last weekly summary."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.last_turn = 0
        self.last_week = 0.0
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            self.last_turn = int(data.get("last_turn", 0))
            self.last_week = float(data.get("last_week", 0.0))
        except (OSError, ValueError, TypeError):
            pass

    def save(self) -> None:
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp = self.path.with_name(f".{self.path.name}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"last_turn": self.last_turn, "last_week": self.last_week}, fh)
        os.replace(tmp, self.path)


class Reviewer:
    """Decides when to review and runs it. Times come from ``clock`` (tests)."""

    def __init__(self, memory: Any, brain: Callable[[], Any], state_path: Path, clock: Callable[[], float] = time.time):
        self.memory = memory  # store.MemoryService
        self.brain = brain
        self.state = ReviewState(state_path)
        self.clock = clock
        self.last_activity = clock()
        self.busy = False  # a request is running
        self.locked = False
        self.last_result = ""

    def activity(self) -> None:
        self.last_activity = self.clock()

    def due(self) -> bool:
        idle = self.clock() - self.last_activity
        return not self.busy and (idle >= IDLE_AFTER or (self.locked and idle >= IDLE_LOCKED))

    async def run_once(self) -> tuple[int, int]:
        """Review the turns not reviewed yet. Returns (turns, changes applied)."""
        core: MemoryCore = self.memory.core
        turns = await self.memory.run(pending_turns, core.conn, self.state.last_turn)
        if not turns:
            return 0, 0
        brain = self.brain()
        quota = brain.quota().used_percent
        if quota is not None and quota >= QUOTA_STOP:
            self.last_result = f"waiting: quota at {quota:.0f}%"
            return 0, 0
        text = await self.memory.run(build_text, core, turns)
        from linux_jarvis import prompts

        before = await self.memory.run(lambda: len(core.changes.all()))
        # Tool calls made by the review session (memory tools, headless request with
        # no turn) are labelled "review"; a user's own request never is (store.py).
        self.memory.reviewing = True
        try:
            answer = await brain.oneshot(
                kind="review", system=prompts.load("review"), text=text, model="quick", tools="memory"
            )
        finally:
            self.memory.reviewing = False
        edits, refused = vetted(self.memory, parse_edits(answer))
        applied, skipped = await self.memory.run(apply_edits, core, edits)
        skipped = refused + skipped
        after = await self.memory.run(lambda: len(core.changes.all()))
        self.state.last_turn = int(turns[-1]["id"])
        await self.memory.run(self.state.save)
        changes = max(applied, after - before)
        self.last_result = f"reviewed {len(turns)} turns, {changes} changes" + (
            f", skipped: {'; '.join(skipped)}" if skipped else ""
        )
        log.info("memory review: %d turns, %d changes, %d skipped", len(turns), changes, len(skipped))
        return len(turns), changes

    def week_due(self) -> bool:
        if self.state.last_week == 0.0:
            self.state.last_week = self.clock()  # first start: the first summary comes in a week
            self.state.save()
            return False
        return self.clock() - self.state.last_week >= WEEK

    async def weekly(self) -> tuple[str, int]:
        core: MemoryCore = self.memory.core
        changes = await self.memory.run(core.week, self.clock())
        self.state.last_week = self.clock()
        await self.memory.run(self.state.save)
        return (weekly_text(changes), len(changes)) if changes else ("", 0)
