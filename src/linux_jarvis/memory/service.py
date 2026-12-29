"""The memory subsystem: registers "memory" and "recipes", keeps the index in sync with
the files, writes the journal, starts app notes, runs "aprende isso", the review, the
weekly summary and retention (K07, K24-K26; M1-M6).

Socket command ``memory`` (args ``action`` + fields): list, search, remember, edit,
forget, undo, week, recipes, learn, context, rebuild, review. Changes are refused
when the client was started by the daemon itself (plan 1906-1909).
Owner: memory.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import logging
import time
from pathlib import Path
from typing import Any

from linux_jarvis import errors
from linux_jarvis.core.events import (
    ActiveWindowChanged,
    AppWindowOpened,
    RequestDone,
    RequestStarted,
    RequestStep,
    Say,
    ScreenLocked,
)
from linux_jarvis.i18n import t
from linux_jarvis.memory import learn, recipes, retention, seed, text
from linux_jarvis.memory.events import (
    MemoryForgotten,
    MemoryReviewed,
    RecipeLearned,
    ToolCalled,
    WeeklySummaryReady,
)
from linux_jarvis.memory.recipes import RecipeService
from linux_jarvis.memory.review import Reviewer, weekly_text
from linux_jarvis.memory.store import MemoryService
from linux_jarvis.server import Reply, Request
from linux_jarvis.subsystem import DaemonContext, DoctorCheck, Level, Subsystem, SubsystemStatus

log = logging.getLogger(__name__)

TICK = 60.0  # seconds between checks for review, weekly summary, retention, lessons
MAX_TURN_TEXTS = 50
MAX_TURN_CALLS = 40  # tool calls kept per turn for the recipe it may teach
WRITE_ACTIONS = frozenset({"remember", "edit", "forget", "undo", "learn", "rebuild", "review"})


def _item(e: Any) -> dict[str, Any]:
    return {
        "id": e.id,
        "kind": e.kind,
        "about": e.about,
        "body": e.body,
        "path": e.path,
        "source": e.source,
        "created": e.created,
        "updated": e.updated,
    }


class MemorySubsystem(Subsystem):
    name = "memory"

    def __init__(self) -> None:
        self.ctx: DaemonContext | None = None
        self.memory: MemoryService | None = None
        self.recipes: RecipeService | None = None
        self.reviewer: Reviewer | None = None
        self.lesson: learn.Lesson | None = None
        self._turns: dict[int, str] = {}
        self._steps: dict[int, list[str]] = {}
        self._calls: dict[int, list[tuple[str, dict[str, Any], bool]]] = {}
        self._active_app: str | None = None
        self._tasks: list[asyncio.Task[None]] = []
        self._stop = asyncio.Event()
        self._unsubscribe: list[Any] = []
        self._indexed = False
        self._last_purge = 0.0
        self._error = ""

    # ------------------------------------------------------------------ lifecycle

    async def start(self, ctx: DaemonContext) -> None:
        self.ctx = ctx
        backends = ctx.backends
        self.memory = MemoryService(ctx.paths, redact=lambda: backends.secrets.redact)
        await self.memory.open()
        self.memory.context_hook = self._context_lines
        self.memory.on_forget = lambda item: ctx.bus.post(MemoryForgotten(item_id=item.id, kind=item.kind))
        self.recipes = RecipeService(self.memory, turn_text=self._turn_text, turn_id=self._turn_id)
        self.reviewer = Reviewer(
            self.memory,
            lambda: backends.brain,
            ctx.paths.state_dir / "memory" / "review.json",
        )
        backends.register("memory", self.memory)
        backends.register("recipes", self.recipes)
        ctx.commands.add("memory", self.on_command)
        bus = ctx.bus
        self._unsubscribe = [
            bus.subscribe(RequestStarted, self._on_started),
            bus.subscribe(RequestStep, self._on_step),
            bus.subscribe(ToolCalled, self._on_tool),
            bus.subscribe(RequestDone, self._on_done),
            bus.subscribe((ActiveWindowChanged, AppWindowOpened), self._on_window),
            bus.subscribe(ScreenLocked, self._on_locked),
        ]
        self._tasks = [
            asyncio.create_task(self._index_and_watch(), name="memory-watch"),
            asyncio.create_task(self._loop(), name="memory-loop"),
        ]

    async def stop(self) -> None:
        self._stop.set()
        for unsub in self._unsubscribe:
            unsub()
        for task in self._tasks:
            task.cancel()
        for task in self._tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        if self.memory is not None:
            await self.memory.close()

    def status(self) -> SubsystemStatus:
        if self._error:
            return SubsystemStatus(Level.WARN, self._error)
        bad = self.recipes.files.errors if self.recipes and self.memory and self.memory._core else {}
        if bad:
            return SubsystemStatus(Level.WARN, f"recipe {next(iter(bad))} could not be read")
        return SubsystemStatus(Level.OK)

    async def doctor_check(self) -> list[DoctorCheck]:
        if self.memory is None:
            return [
                DoctorCheck(t("memory.doctor.memory"), False, t("memory.doctor.not_started"), t("memory.doctor.report"))
            ]
        core = self.memory.core
        try:
            counts = await self.memory.run(core.index.count)
            on_disk = await self.memory.run(lambda: sum(len(v) for v in core.files.all_entries().values()))
            indexed = sum(counts.values())
        except Exception as exc:
            return [
                DoctorCheck(t("memory.doctor.index"), False, f"{type(exc).__name__}: {exc}", t("memory.doctor.restart"))
            ]
        checks = [
            DoctorCheck(
                t("memory.doctor.index"),
                indexed == on_disk,
                t("memory.doctor.indexed", indexed=indexed, on_disk=on_disk),
                "" if indexed == on_disk else t("memory.doctor.rebuilds"),
            )
        ]
        bad = self.recipes.files.errors if self.recipes else {}
        checks.append(
            DoctorCheck(
                t("memory.doctor.recipes"),
                not bad,
                "; ".join(f"{k}: {v}" for k, v in bad.items()) or t("memory.doctor.recipes_ok"),
                t("memory.doctor.recipes_fix") if bad else "",
            )
        )
        return checks

    # ------------------------------------------------------------------ background

    async def _index_and_watch(self) -> None:
        assert self.memory is not None
        core = self.memory.core
        try:
            await self.memory.run(seed.import_seeds, core.files)
            stats = await self.memory.run(core.rebuild)
            self._indexed = True
            log.info("memory index ready: %s", stats)
        except Exception as exc:
            log.exception("memory index rebuild failed")
            self._error = f"memory index: {type(exc).__name__}"
        from watchfiles import awatch

        root = core.files.root

        def wanted(_change: Any, path: str) -> bool:
            name = Path(path).name
            return not name.startswith(".") and name.endswith((".md", ".toml"))

        try:
            async for changes in awatch(root, watch_filter=wanted, stop_event=self._stop, debounce=400):
                rels = {core.files.rel(Path(p)) for _c, p in changes if core.files.is_item_file(Path(p))}
                for rel in sorted(rels):
                    done = await self.memory.run(core.reindex_changed, rel)
                    if done is not None:  # None: our own write, already indexed
                        log.info("memory file changed by hand: %s (%d written, %d deleted)", rel, *done)
                        if done[1] and self.ctx is not None:  # removed in the screen or the file
                            self.ctx.bus.post(MemoryForgotten(item_id="", kind=""))
        except Exception as exc:  # the files still work; only manual edits wait for a restart
            log.exception("memory watcher stopped")
            self._error = f"memory watcher: {type(exc).__name__}"

    async def _loop(self) -> None:
        while not self._stop.is_set():
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._stop.wait(), TICK)
            if self._stop.is_set():
                return
            try:
                await self.tick()
            except Exception:
                log.exception("memory tick failed")

    async def tick(self, now: float | None = None) -> None:
        """One round of the periodic work (public for tests)."""
        assert self.memory is not None and self.reviewer is not None and self.ctx is not None
        now = now or time.time()
        if now - self._last_purge >= retention.EVERY:
            days = int(self.ctx.config.get("privacy.keep_conversations_days") or retention.DEFAULT_DAYS)
            core = self.memory.core
            removed = await self.memory.run(retention.purge, core.conn, core.changes, days=days, now=now)
            removed |= await self.memory.run(retention.expire_files, self.ctx.paths, days=days, now=now)
            self._last_purge = now
            log.info("retention: %s", removed)
        if self.lesson is not None and self.lesson.expired(now):
            await self.finish_lesson()
        if self.reviewer.due():
            turns, changes = await self.reviewer.run_once()
            if turns:
                self.ctx.bus.post(MemoryReviewed(turns=turns, changes=changes))
        if self.reviewer.week_due():
            summary, count = await self.reviewer.weekly()
            if count:
                self.ctx.bus.post(WeeklySummaryReady(text=summary, count=count))
                # Shown, never spoken (M6): voice puts ``show`` in a notification.
                self.ctx.bus.post(Say(turn_id=None, text="", show=summary))

    # ------------------------------------------------------------------ events

    def _turn_text(self) -> str:
        req = self.ctx.current_request() if self.ctx else None
        return self._turns.get(req.turn_id, "") if req and req.turn_id is not None else ""

    def _turn_id(self) -> int | None:
        req = self.ctx.current_request() if self.ctx else None
        return req.turn_id if req else None

    async def _on_started(self, ev: RequestStarted) -> None:
        self._turns[ev.turn_id] = ev.text
        while len(self._turns) > MAX_TURN_TEXTS:
            self._turns.pop(next(iter(self._turns)))
        if self.reviewer:
            self.reviewer.busy = True
            self.reviewer.activity()
        if self.lesson is not None and learn.stop_phrase(ev.text):
            await self.finish_lesson()
            return
        starts, name = learn.start_phrase(ev.text)
        if starts:
            self.start_lesson(name)

    def _on_step(self, ev: RequestStep) -> None:
        if ev.turn_id is not None and ev.ok:
            self._steps.setdefault(ev.turn_id, []).append(ev.text)

    def _on_tool(self, ev: ToolCalled) -> None:
        if ev.turn_id is None:
            return
        calls = self._calls.setdefault(ev.turn_id, [])
        if len(calls) < MAX_TURN_CALLS:
            calls.append((ev.tool, dict(ev.args), ev.ok))
        while len(self._calls) > MAX_TURN_TEXTS:
            self._calls.pop(next(iter(self._calls)))

    async def _learn_turn(self, ev: RequestDone, calls: list[tuple[str, dict[str, Any], bool]]) -> None:
        """A new task with several steps worked: save it as a recipe by itself (plan 912),
        so the next similar request finds it in the context (``recipes:``) and runs it
        in one call, whether or not Claude saved it."""
        request = self._turns.get(ev.turn_id, "")
        if ev.state != "done" or self.lesson is not None or self.recipes is None:
            return
        recipe = recipes.from_turn(request, calls)
        if recipe is None:
            return
        # Already known only when it is the same task: the same words run a recipe, or one
        # has the same steps. A fuzzy look-alike (shared folder names) is another task.
        known = await self.recipes.list()
        if recipes.exact(request, known) or any(list(r.steps) == list(recipe.steps) for r in known):
            return
        names = {r.name for r in known}
        name, n = recipe.name, 2
        while name in names:  # saving under a taken name would merge two tasks
            name, n = f"{recipe.name}-{n}", n + 1
        recipe = dataclasses.replace(recipe, name=name)
        try:
            saved = await self.recipes.save(recipe, from_turn=False)
        except errors.JarvisError as exc:  # a secret in a step, a full disk
            log.info("recipe from turn %s not saved: %s", ev.turn_id, exc.code)
            return
        log.info("recipe %s learned from turn %s (%d steps)", saved.name, ev.turn_id, len(saved.steps))
        if self.ctx:
            self.ctx.bus.post(RecipeLearned(name=saved.name, steps=len(saved.steps)))

    async def _on_done(self, ev: RequestDone) -> None:
        if self.reviewer:
            self.reviewer.busy = False
            self.reviewer.activity()
        steps = self._steps.pop(ev.turn_id, [])
        calls = self._calls.pop(ev.turn_id, [])
        if self.recipes is not None:
            # Core fills ``trips`` when it knows them; None keeps recipe runs at NULL
            # ("not known"), never a made-up 1.
            await self.recipes.fill_trips(ev.turn_id, ev.trips)
            await self._learn_turn(ev, calls)
        if not steps or self.memory is None:
            return
        # What was done, not what was said: the request text is conversation text and
        # stays only 30 days (plan 952, 2405-2418); the journal stays until deleted.
        line = f"{time.strftime('%H:%M', time.localtime(ev.at))} ({ev.state}): " + "; ".join(s[:80] for s in steps[:5])
        try:
            self.memory.check(line)
            await self.memory.run(self.memory.core.remember, line, kind="journal", about=None, source="journal")
        except errors.JarvisError:
            log.info("journal line skipped: the filter found a secret")

    async def _on_window(self, ev: ActiveWindowChanged | AppWindowOpened) -> None:
        self._active_app = ev.app
        if self.lesson is not None:
            self.lesson.observe(ev.app, ev.title)
        # First use of an app by a request: start its note (plan 910).
        # shortcut: only the file with its header; what worked in the app is added by the
        # review session (kind app) and by "remember kind=app". Evolve: read the app's help,
        # menus and shortcuts through look on first use (needs desktop's menu listing).
        if self.reviewer and self.reviewer.busy and self.memory is not None and ev.app:
            files = self.memory.core.files
            await self.memory.run(files.ensure_file, files.rel_for("app", ev.app))

    def _on_locked(self, ev: ScreenLocked) -> None:
        if self.reviewer:
            self.reviewer.locked = ev.locked

    # ------------------------------------------------------------------ lessons

    def start_lesson(self, name: str = "") -> learn.Lesson:
        self.lesson = learn.new_lesson(name)
        log.info("lesson started: %s", self.lesson.name)
        return self.lesson

    async def finish_lesson(self) -> str:
        lesson, self.lesson = self.lesson, None
        if lesson is None or self.recipes is None:
            return ""
        recipe = lesson.to_recipe()
        if recipe is None:
            log.info("lesson %s ended with nothing observed", lesson.name)
            return ""
        assert self.memory is not None
        saved = await self.recipes.save(recipe, from_turn=False)
        if self.ctx:
            self.ctx.bus.post(RecipeLearned(name=saved.name, steps=len(saved.steps)))
        return saved.name

    def _context_lines(self, request: str) -> list[str]:
        """Extra context lines (runs on the memory thread): recipes that match, a lesson."""
        lines: list[str] = []
        if self.recipes is not None:
            found = self.recipes.files.match(request)
            if found:
                lines.append(f"recipes: {found[0].name} (worked {found[0].runs} times)")
        if self.lesson is not None:
            lines.append(t("memory.learn.on", recipe=self.lesson.name))
        return lines

    # ------------------------------------------------------------------ socket

    async def on_command(self, req: Request, reply: Reply) -> Any:
        assert self.memory is not None and self.recipes is not None and self.reviewer is not None
        action = str(req.arg("action") or "list")
        if action in WRITE_ACTIONS and req.peer.from_jarvis:
            raise text.error("from_jarvis")
        mem, core = self.memory, self.memory.core
        try:
            if action == "list":
                kind = req.arg("kind") or None
                items = await mem.run(core.listing, kind, int(req.arg("limit") or 200))
                return {"items": [_item(e) for e in items]}
            if action == "search":
                started = time.perf_counter()
                found = await mem.run(
                    core.recall,
                    str(req.arg("query") or ""),
                    kind=req.arg("kind") or None,
                    limit=int(req.arg("limit") or 6),
                )
                ms = (time.perf_counter() - started) * 1000
                return {"items": [_item(e) for e in found], "ms": round(ms, 2)}
            if action == "remember":
                item = await mem.remember(
                    str(req.arg("text") or ""),
                    kind=str(req.arg("kind") or "fact"),
                    about=req.arg("about") or None,
                    source="cli",
                )
                verb = "updated" if item.updated > item.created else "saved"
                return {"item": _item(item), "message": f"{verb} {item.id}"}
            if action == "edit":
                item = await mem.edit(str(req.arg("id")), str(req.arg("text") or ""))
                return {"item": _item(item), "message": f"changed {item.id}"}
            if action == "forget":
                gone = await mem.forget(str(req.arg("id")))
                if gone is None:
                    raise text.error("no_item", id=req.arg("id"))
                return {"item": _item(gone), "message": f"forgot {gone.id}"}
            if action == "undo":
                n = req.arg("n")
                change = await mem.run(core.undo, int(n) if n is not None else None)
                return {"undone": change.n, "message": f"undid change {change.n}"}
            if action == "week":
                changes = await mem.run(core.week)
                return {
                    "text": weekly_text(changes),
                    "changes": [
                        {"n": c.n, "op": c.op, "kind": c.kind, "source": c.source, "undone": u} for c, u in changes
                    ],
                }
            if action == "recipes":
                items = await self.recipes.list()
                return {
                    "recipes": [
                        {
                            "name": r.name,
                            "runs": r.runs,
                            "failures": r.failures,
                            "retired": r.retired,
                            "says": list(r.says),
                        }
                        for r in items
                    ]
                }
            if action == "learn":
                if req.arg("on", True):
                    lesson = self.start_lesson(str(req.arg("name") or ""))
                    return {"learning": lesson.name}
                return {"learned": await self.finish_lesson()}
            if action == "context":
                block = await mem.context_block(str(req.arg("text") or ""), app=req.arg("app") or None)
                return {"context": block}
            if action == "rebuild":
                return {"stats": await mem.run(core.rebuild)}
            if action == "review":
                turns, changes = await self.reviewer.run_once()
                return {"turns": turns, "changes": changes, "result": self.reviewer.last_result}
        except (TypeError, ValueError) as exc:
            raise text.error("bad_args", detail=str(exc)) from None
        raise text.error("bad_args", detail=f"unknown action {action!r}")


def create() -> Subsystem:
    return MemorySubsystem()
