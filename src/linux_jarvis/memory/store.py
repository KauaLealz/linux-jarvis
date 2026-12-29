"""The memory: files + index + change log, and the context lines each request gets.

``MemoryCore`` is synchronous and used from one thread at a time (sqlite3 objects
stay on the thread that made them): the daemon runs it on a single worker thread
through ``MemoryService`` (the ``MemoryBackend`` registered as "memory"); the
``jarvis memory`` screen uses it directly in its own process.

Rules it enforces (plan 945-952, 2319-2321):
- every item has a date, an origin and keywords in Portuguese and English;
- newer information replaces older (same kind and subject, similar text);
- passwords, codes, card and document numbers are refused before any write;
- the profile holds at most 1500 characters;
- forgetting deletes the item from its file, the index and the copies (its change
  history, the journal lines, the logged request and action text that quote it, the
  jarvis.db backups and saved Claude conversations that hold it); other memory items
  are never rewritten. ``MemoryService.on_forget`` tells core to drop the live
  conversation that saw it;
- the review (source "review") never writes, changes or removes a rule or a
  correction: those need the user (plan 948-949);
- watch's corrections (source "watch", a refused kind of offer) never replace one
  another, so none of them goes away (plan 2418).
Owner: memory (K07).
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import contextvars
import errno
import functools
import logging
import sqlite3
import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import replace
from typing import Any, TypeVar

from rapidfuzz import fuzz, utils

from linux_jarvis import errors
from linux_jarvis.memory import db, retention, text
from linux_jarvis.memory import filter as secret_filter
from linux_jarvis.memory import keywords as kw
from linux_jarvis.memory.api import MEMORY_KINDS, MemoryItem
from linux_jarvis.memory.changes import Change, ChangeLog
from linux_jarvis.memory.files import PROFILE_LIMIT, Entry, MemoryFiles, clean_text, new_id
from linux_jarvis.memory.index import Hit, Index
from linux_jarvis.paths import Paths
from linux_jarvis.policy.types import Origin, RequestContext

log = logging.getLogger(__name__)

T = TypeVar("T")

#: Context limits (plan 1719-1720, 2373-2375): six items, 1200 characters of memories.
CONTEXT_ITEMS = 6
CONTEXT_CHARS = 1200
FORGOTTEN = "[forgotten]"
#: Similarity (0-100) above which a new item replaces an older one of the same kind.
SAME_SUBJECT = 60  # when both have the same "about"
SAME_TEXT = 80  # when neither says what it is about

#: Redactor from the vault's SecretFilter; returns the text with secrets removed.
Redactor = Callable[[str], str]
#: Kinds only the user may write: the review never adds, changes or removes them.
USER_KINDS = ("rule", "correction")
REVIEW = "review"
#: Watch saves a refused kind of offer as a correction that never expires (plan 2418).
WATCH = "watch"

#: The request a memory tool call belongs to, set by the memory tools around their
#: backend call. Lets ``MemoryService`` tell the review session's own calls apart.
caller: contextvars.ContextVar[RequestContext | None] = contextvars.ContextVar("memory_caller", default=None)


@contextlib.contextmanager
def calling(req: RequestContext) -> Iterator[None]:
    token = caller.set(req)
    try:
        yield
    finally:
        caller.reset(token)


def to_item(e: Entry) -> MemoryItem:
    return MemoryItem(
        id=e.id,
        kind=e.kind,
        body=e.body,
        about=e.about,
        created=e.created,
        updated=e.updated,
        source=e.source,
        path=e.path,
    )


def check_secrets(body: str, redact: Redactor | None = None) -> None:
    """Raise the user-facing refusal when ``body`` holds a secret."""
    found = secret_filter.secret_kind(body)
    if found is None and redact is not None:
        try:
            if redact(body) != body:
                found = "memory.secret.vault"
        except errors.JarvisError as exc:
            # The vault module is not built: there are no vault passwords to look for;
            # our own pattern filter above already ran.
            if exc.code != "not_built":
                raise
    if found:
        from linux_jarvis.i18n import t

        raise text.error("secret", what=t(found))


class MemoryCore:
    def __init__(self, paths: Paths, *, redact: Redactor | None = None) -> None:
        self.paths = paths
        self.files = MemoryFiles(paths.memory_dir)
        self.files.ensure()
        self.conn: sqlite3.Connection = db.connect(paths.db_file)
        self.index = Index(self.conn)
        self.changes = ChangeLog(paths.state_dir / "memory" / "changes.jsonl")
        self.redact = redact

    def close(self) -> None:
        self.conn.close()

    # ------------------------------------------------------------------ index

    def rebuild(self) -> dict[str, int]:
        return self.index.rebuild(self.files)

    def reindex(self, rel: str) -> tuple[int, int]:
        return self.index.sync_file(rel, self.files.entries(rel) if (self.files.root / rel).exists() else [])

    def reindex_changed(self, rel: str) -> tuple[int, int] | None:
        """Reindex a file the watcher saw change; None when the change was our own write."""
        if self.files.own_write(rel):
            return None
        return self.reindex(rel)

    # ------------------------------------------------------------------ writes

    def remember(
        self,
        body: str,
        *,
        kind: str,
        about: str | None,
        source: str,
        keywords: Sequence[str] = (),
        now: float | None = None,
    ) -> Entry:
        """Save an item, or replace the older item it corrects. Returns the saved entry."""
        now = now or time.time()
        body = clean_text(body)
        about = clean_text(about) if about else None
        if not body:
            raise text.error("empty")
        if kind not in (*MEMORY_KINDS, "journal"):
            raise text.error("bad_kind", kind=kind, kinds=", ".join(MEMORY_KINDS))
        if source == REVIEW and kind in USER_KINDS:
            raise text.error("review_no_rule")
        if kind == "app" and not about:
            raise text.error("app_needs_about")
        check_secrets(body, self.redact)
        if about:
            check_secrets(about, self.redact)
        old = self._replaces(kind, about, body)
        if source == WATCH and old is not None and old.body.casefold() != body.casefold():
            # Each refused kind of offer is its own correction (all are about "watch"):
            # a refusal about one app must not take the place of another's.
            old = None
        rel = self.files.rel_for(kind, about, now)
        if kind == "profile":
            size = sum(len(e.body) for e in self.index.by_kind("profile") if old is None or e.id != old.id) + len(body)
            if size > PROFILE_LIMIT:
                raise text.error("profile_full", limit=PROFILE_LIMIT, size=size)
        words = tuple(kw.keywords(body, about, list(keywords)))
        if old is not None:
            entry = replace(old, body=body, about=about or old.about, updated=now, source=source, keywords=words)
            entry = replace(entry, path=rel if kind != "journal" else old.path)
            self.files.put(entry, old_path=old.path)
            self.index.upsert(entry)
            self.changes.add("update", id=entry.id, kind=kind, source=source, before=old, after=entry, now=now)
        else:
            entry = Entry(new_id(kind), kind, body, rel, about, now, now, source, words)
            self.files.put(entry)
            self.index.upsert(entry)
            if kind != "journal":
                self.changes.add("add", id=entry.id, kind=kind, source=source, after=entry, now=now)
        return entry

    def edit(self, item_id: str, body: str, *, source: str = "cli", now: float | None = None) -> Entry:
        """Correct an item's text (keywords are recomputed)."""
        now = now or time.time()
        old = self.get(item_id)
        if old is None:
            raise text.error("no_item", id=item_id)
        if source == REVIEW and old.kind in USER_KINDS:
            raise text.error("review_no_rule")
        body = clean_text(body)
        if not body:
            raise text.error("empty")
        check_secrets(body, self.redact)
        if old.kind == "profile":
            size = sum(len(e.body) for e in self.index.by_kind("profile") if e.id != old.id) + len(body)
            if size > PROFILE_LIMIT:
                raise text.error("profile_full", limit=PROFILE_LIMIT, size=size)
        entry = replace(old, body=body, updated=now, source=source, keywords=tuple(kw.keywords(body, old.about)))
        self.files.put(entry)
        self.index.upsert(entry)
        self.changes.add("update", id=entry.id, kind=entry.kind, source=source, before=old, after=entry, now=now)
        return entry

    def forget(self, item_id: str, *, purge: bool = True, source: str = "cli") -> Entry | None:
        """Remove an item. ``purge`` (the user asked) also deletes every copy and the
        change history about it, so it cannot be undone; the review keeps a copy for undo."""
        entry = self.get(item_id)
        if entry is None:
            return None
        if source == REVIEW:
            if entry.kind in USER_KINDS:
                raise text.error("review_no_rule")
            purge = False  # the review's removals stay undoable (weekly summary)
        self.files.remove(entry.path, entry.id)
        self.index.delete(entry.id)
        if purge:
            self.changes.purge(entry.id)
            self._scrub_copies(entry)
        else:
            self.changes.add("delete", id=entry.id, kind=entry.kind, source=source, before=entry)
        return entry

    def undo(self, n: int | None = None) -> Change:
        """Undo change ``n`` (default: the last one not undone). Returns the change undone."""
        change = self.changes.last_undoable() if n is None else self.changes.get(n)
        if change is None or change.op == "undo" or change.n in self.changes.undone():
            raise text.error("no_change", n=n if n is not None else "")
        if change.op == "add":
            current = self.get(change.id)
            if current is not None:
                self.files.remove(current.path, current.id)
                self.index.delete(current.id)
        elif change.op in ("update", "delete") and change.before is not None:
            current = self.get(change.id)
            self.files.put(change.before, old_path=current.path if current else None)
            self.index.upsert(change.before)
        else:
            raise text.error("undo_gone", n=change.n)
        self.changes.add("undo", id=change.id, kind=change.kind, source="cli", ref=change.n)
        return change

    def _replaces(self, kind: str, about: str | None, body: str) -> Entry | None:
        """The older item this one corrects (plan 945: newer information replaces older)."""
        if kind == "journal":
            return None
        # Same kind only: a correction (asks nothing) must never take over a rule
        # (which needs the user's yes), and keeps its own kind.
        same_kinds = (kind,)
        if kind in ("app", "profile"):
            candidates = [e for k in same_kinds for e in self.index.by_kind(k, about if kind == "app" else None)]
        else:  # facts can be many: compare only with the closest matches
            terms = kw.fts_groups(f"{about or ''} {body}")
            candidates = [h.entry for h in self.index.search(terms, kinds=same_kinds, limit=20)]
        best: tuple[float, Entry] | None = None
        for e in candidates:
            if about and e.about and e.about.casefold() == about.casefold():
                limit = SAME_SUBJECT
            elif not about and not e.about:
                limit = SAME_TEXT
            else:
                limit = 95
            # shortcut: text similarity decides "same subject"; the review session merges
            # the duplicates it misses. Evolve: ask the review model when unsure.
            s = fuzz.token_sort_ratio(body, e.body, processor=utils.default_process)
            if s >= limit and (best is None or s > best[0]):
                best = (s, e)
        return best[1] if best else None

    def _scrub_copies(self, entry: Entry) -> None:
        """Erase the copies of a forgotten item: the journal lines, the logged request
        and action texts that quote it, and the backups and saved Claude conversations
        that hold it. Other memory items are left alone, even when they share words with
        it (they are not copies)."""
        body = entry.body
        if len(body) < 6:
            return
        dropped = retention.drop_copies(self.paths, entry.id, body)
        if any(dropped.values()):
            log.info("forget: deleted copies %s", dropped)
        for rel in self.files.scrub(body, FORGOTTEN, prefix="journal/"):
            for e in self.files.entries(rel):  # the keywords were a copy too
                if FORGOTTEN in e.body:
                    self.files.put(replace(e, keywords=tuple(kw.keywords(e.body, e.about))))
            self.reindex(rel)
        like = f"%{body}%"
        self.conn.execute(
            "UPDATE actions SET summary = replace(summary, ?, ?), undo = replace(undo, ?, ?)"
            " WHERE summary LIKE ? OR undo LIKE ?",
            (body, FORGOTTEN, body, FORGOTTEN, like, like),
        )
        self.conn.execute(
            "UPDATE turns SET request = replace(request, ?, ?), answer = replace(answer, ?, ?)"
            " WHERE request LIKE ? OR answer LIKE ?",
            (body, FORGOTTEN, body, FORGOTTEN, like, like),
        )

    # ------------------------------------------------------------------ reads

    def get(self, item_id: str) -> Entry | None:
        return self.index.get(item_id)

    def recall(self, query: str, *, kind: str | None = None, limit: int = 6, touch: bool = True) -> list[Entry]:
        terms = kw.fts_groups(query)
        hits = self.index.search(terms, kinds=[kind] if kind else None, limit=limit)
        if touch and hits:
            self.index.touch(h.entry.id for h in hits)
        return [h.entry for h in hits]

    def listing(self, kind: str | None = None, limit: int = 500) -> list[Entry]:
        return self.index.listing(kind, limit)

    def profile(self) -> list[Entry]:
        return self.index.by_kind("profile")

    def app_note(self, app: str) -> list[Entry]:
        return self.index.by_kind("app", app)

    def app_names(self) -> list[str]:
        return [
            r[0]
            for r in self.conn.execute("SELECT DISTINCT about FROM memories WHERE kind = 'app' AND about IS NOT NULL")
        ]

    def week(self, now: float | None = None) -> list[tuple[Change, bool]]:
        """Changes of the last 7 days (not counting undos), each with "was it undone"."""
        now = now or time.time()
        done = self.changes.undone()
        return [(c, c.n in done) for c in self.changes.since(now - 7 * 86400) if c.op != "undo"]

    # ------------------------------------------------------------------ context

    def context(
        self,
        request: str,
        *,
        app: str | None = None,
        names: Sequence[str] = (),
        extra_lines: Sequence[str] = (),
    ) -> str:
        """The memory lines of a request's context block (plan 1706-1720, 2371-2375).

        profile always (capped at 1500); then up to six items in at most 1200
        characters: memories and rules that match, and the note of the active or
        mentioned app.
        """
        lines: list[str] = []
        profile = "; ".join(e.body for e in self.profile())
        if profile:
            lines.append(f"profile: {profile[:PROFILE_LIMIT]}")
        terms = kw.fts_groups(request, app=app, names=list(names))
        hits: list[Hit] = self.index.search(terms, exclude=("profile", "journal"), limit=CONTEXT_ITEMS * 3)
        apps = [a for a in [app, *self._mentioned_apps(request)] if a]
        app_items: list[Entry] = []
        for a in dict.fromkeys(apps):
            app_items += [e for e in self.app_note(a) if e.source != "auto"]
        groups: dict[str, list[str]] = {"memories": [], "rules": [], "app notes": []}
        budget, count, used = CONTEXT_CHARS, 0, set()
        ordered = [("app notes", e) for e in app_items] + [
            (
                "rules"
                if h.entry.kind in ("rule", "correction")
                else "app notes"
                if h.entry.kind == "app"
                else "memories",
                h.entry,
            )
            for h in hits
        ]
        for group, e in ordered:
            if count >= CONTEXT_ITEMS or e.id in used:
                continue
            piece = f"{e.about} - {e.body}" if group == "app notes" and e.about else e.body
            if len(piece) > budget:
                continue
            groups[group].append(piece)
            used.add(e.id)
            budget -= len(piece) + 2
            count += 1
        for group in ("memories", "rules"):
            if groups[group]:
                lines.append(f"{group}: {'; '.join(groups[group])}")
        lines += list(extra_lines)
        if groups["app notes"]:
            lines.append(f"app notes: {'; '.join(groups['app notes'])}")
        return "\n".join(lines)

    def _mentioned_apps(self, request: str) -> list[str]:
        words = {kw.fold(w) for w in kw.words(request)}
        out = []
        for name in self.app_names():
            terms = {kw.fold(p) for p in kw.app_terms(name)} | {kw.fold(name)}
            if words & terms:
                out.append(name)
        return out


def disk_full(exc: BaseException) -> bool:
    """SQLite's "database or disk is full" or a file write with no space left."""
    if isinstance(exc, sqlite3.Error):
        return (getattr(exc, "sqlite_errorcode", 0) or 0) & 0xFF == sqlite3.SQLITE_FULL
    return isinstance(exc, OSError) and exc.errno in (errno.ENOSPC, errno.EDQUOT)


class MemoryService:
    """``MemoryBackend`` for the daemon: runs ``MemoryCore`` on one worker thread."""

    def __init__(self, paths: Paths, *, redact: Callable[[], Redactor | None] | None = None) -> None:
        self.paths = paths
        self._redactor = redact or (lambda: None)
        self._pool = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="memory")
        self._core: MemoryCore | None = None
        #: True while the review session runs; its own tool calls are labelled "review".
        self.reviewing = False
        #: Extra context lines (recipes that match, a lesson running); runs on the memory thread.
        self.context_hook: Callable[[str], list[str]] = lambda _request: []
        #: Called with the item the user forgot (not the review's undoable removals).
        self.on_forget: Callable[[MemoryItem], None] = lambda _item: None

    async def run(self, fn: Callable[..., T], *args: Any, **kwargs: Any) -> T:
        """Every memory and recipe read and write goes through here: a full disk
        becomes one ``memory_disk_full`` error with a fix (plan 2619-2684)."""
        loop = asyncio.get_running_loop()
        try:
            return await loop.run_in_executor(self._pool, functools.partial(fn, *args, **kwargs))
        except (sqlite3.Error, OSError) as exc:
            if disk_full(exc):
                raise text.error("disk_full") from exc
            raise

    async def open(self) -> None:
        """Open the files and the index. The rebuild from the files runs afterwards
        (``MemoryCore.rebuild``) so a large memory never delays the daemon start."""
        self._core = await self.run(MemoryCore, self.paths)

    @property
    def core(self) -> MemoryCore:
        if self._core is None:
            raise errors.internal("memory used before it was opened")
        return self._core

    async def close(self) -> None:
        if self._core is not None:
            await self.run(self._core.close)
            self._core = None
        self._pool.shutdown(wait=False)

    def check(self, *texts: str | None) -> None:
        """Both secret filters (ours and the vault's), on the core loop where the vault
        module lives. Every write path calls it before dispatching to the memory thread."""
        redact = self._redactor()
        for t in texts:
            if t:
                check_secrets(clean_text(t), redact)

    def _from_review(self, source: str | None = None) -> bool:
        """A call made by the review session's own tools (headless, no turn)."""
        if not self.reviewing:
            return False
        req = caller.get()
        if req is not None:
            return req.origin is Origin.SCHEDULE and req.turn_id is None
        return source == Origin.SCHEDULE.value

    # MemoryBackend ----------------------------------------------------------

    async def remember(self, text: str, *, kind: str, about: str | None, source: str) -> MemoryItem:
        self.check(text, about)
        if self._from_review(source):
            source = REVIEW
        return to_item(await self.run(self.core.remember, text, kind=kind, about=about, source=source))

    async def recall(self, query: str, *, kind: str | None, limit: int) -> list[MemoryItem]:
        return [to_item(e) for e in await self.run(self.core.recall, query, kind=kind, limit=limit)]

    async def get(self, id: str) -> MemoryItem | None:
        e = await self.run(self.core.get, id)
        return to_item(e) if e else None

    async def forget(self, id: str) -> MemoryItem | None:
        source = REVIEW if self._from_review() and caller.get() is not None else "cli"
        e = await self.run(self.core.forget, id, source=source)
        if e is None:
            return None
        item = to_item(e)
        if source != REVIEW:
            self.on_forget(item)
        return item

    # Extras (socket command, review, context) ----------------------------------

    async def edit(self, id: str, text: str, *, source: str = "cli") -> MemoryItem:
        self.check(text)
        return to_item(await self.run(self.core.edit, id, text, source=source))

    async def context_block(
        self, request: str, *, app: str | None = None, names: Sequence[str] = (), extra_lines: Sequence[str] = ()
    ) -> str:
        def build() -> str:
            return self.core.context(
                request, app=app, names=names, extra_lines=[*extra_lines, *self.context_hook(request)]
            )

        return await self.run(build)


def open_core(paths: Paths) -> MemoryCore:
    """For the screen and scripts: a core on the calling thread (pattern filter only)."""
    return MemoryCore(paths.ensure())
