"""Recipes: routines that worked, as TOML files (plan 2377-2399; M3, K24).

    name = "prepare-workspace"
    says = ["prepara meu ambiente", "set up my workspace"]
    check = { windows = ["{project}", "Plane"] }
    runs = 4
    failures = 0

    [params.project]
    default = "site"

    [[steps]]
    terminal = { action = "open", cwd = "~/code/{project}", command = "git status" }

The steps are calls to the same tools (tools/recipe.py runs them), so they pass the
same permissions. Two failures in a row retire a recipe until it is saved again.
Each run adds a ``recipe_runs`` row. ``match`` finds the recipe whose ``says``
phrases look like a request (rapidfuzz, on their distinctive words). Only a request that
names a task (``task_like``) is learned, matched or run: "continua", "de novo" or "sim"
make sense only in the conversation.
Owner: memory (K24).
"""

from __future__ import annotations

import logging
import os
import re
import sqlite3
import time
from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

import tomlkit
from rapidfuzz import fuzz, utils
from tomlkit.exceptions import TOMLKitError

from linux_jarvis import brand
from linux_jarvis.memory import text
from linux_jarvis.memory.api import Recipe
from linux_jarvis.memory.store import check_secrets

log = logging.getLogger(__name__)

#: Tools a step may call (a recipe never runs another recipe).
STEP_TOOLS = ("run", "terminal", "open", "look", "act", "listen", "remember", "recall", "forget", "schedule")
#: rapidfuzz score (0-100) for a request to count as one of the ``says`` phrases.
MATCH_SCORE = 82
#: ``trips`` of a run whose turn has not ended yet: stored as NULL, filled in by
#: ``RecipeService.fill_trips`` when the turn ends with its count of trips to Claude.
UNKNOWN_TRIPS = -1
#: Tool calls a turn needs before its steps become a recipe by themselves (plan 912).
#: One is enough: core runs an exact repeat's recipe before the first prompt (``exact``),
#: so even a one-call task costs half the trips the second time (M3). Only a request that
#: names a task (``task_like``) teaches one. ponytail: every such task with an acting step
#: leaves a file; prune by ``runs`` if the folder grows noisy.
LEARN_MIN_CALLS = 1
#: Distinctive words a request needs to name a task (``task_like``).
TASK_MIN_WORDS = 2
#: Words that never tell one task from another: follow-ups, answers and fillers (folded).
CONTROL_WORDS = frozenset(
    f"""
    {brand.SLUG} continua continue continuar continuando prossegue prosseguir segue seguir retoma retomar
    termina terminar resume finish keep going carry go ahead again novo novamente outra vez repete
    repita repetir repeat redo refaz refazer ok okay beleza blz certo claro pode podes pare parar
    stop cancela cancelar cancel espera esperar wait aguarda agora now vai manda tenta tentar try
    obrigado obrigada valeu thanks thank favor aquilo mesmo mesma same coisa thing tudo all resto
    rest onde where parou parei stopped left off estava fazendo doing antes before
    """.split()
)
#: A request that starts with one of these (after fillers) resumes an earlier one.
CONTINUE_WORDS = frozenset(
    """
    continua continue continuar prossegue prosseguir segue retoma retomar termina terminar resume
    finish keep carry again repete repita repeat redo refaz refazer
    """.split()  # noqa: SIM905 - a word list reads better as text
)
_NAME = re.compile(r"[^a-z0-9]+")


def recipe_name(name: str) -> str:
    """File-safe recipe name ("Prepara meu ambiente" -> "prepara-meu-ambiente")."""
    from linux_jarvis.memory.keywords import fold

    return _NAME.sub("-", fold(name)).strip("-")[:60]


def task_words(request: str) -> list[str]:
    """The words of ``request`` that tell its task apart: no path, stopword or control word."""
    from linux_jarvis.memory import keywords

    plain = " ".join(w for w in request.split() if "/" not in w and not w.startswith("~"))
    return [w for w in keywords.words(plain) if keywords.fold(w) not in CONTROL_WORDS]


def task_like(request: str) -> bool:
    """Whether ``request`` names a task by itself: at least ``TASK_MIN_WORDS`` distinctive
    words, and it does not start by resuming an earlier one ("continua", "ok, de novo").
    Only such a request is learned as a recipe, finds one, or runs one before Claude."""
    from linux_jarvis.memory import keywords

    for word in re.findall(r"\w+", keywords.fold(request)):
        if word in CONTINUE_WORDS:
            return False
        if word not in CONTROL_WORDS and keywords.words(word):
            break
    return len(task_words(request)) >= TASK_MIN_WORDS


def _plain(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_plain(v) for v in value]
    if hasattr(value, "unwrap"):
        return value.unwrap()
    return value


def validate(data: Mapping[str, Any], *, name: str) -> Recipe:
    """Recipe from parsed TOML. Raises ValueError with what is wrong."""
    steps_raw = data.get("steps")
    if not isinstance(steps_raw, list) or not steps_raw:
        raise ValueError("it has no [[steps]]")
    steps: list[dict[str, dict[str, Any]]] = []
    for i, step in enumerate(steps_raw):
        if not isinstance(step, Mapping) or len(step) != 1:
            raise ValueError(f"step {i + 1} must call exactly one tool")
        ((tool, args),) = step.items()
        if tool not in STEP_TOOLS:
            raise ValueError(f"step {i + 1} calls {tool!r}; use one of {', '.join(STEP_TOOLS)}")
        if not isinstance(args, Mapping):
            raise ValueError(f"step {i + 1}: the arguments of {tool} must be a table")
        steps.append({str(tool): _plain(args)})
    says = data.get("says", [])
    params = data.get("params", {})
    check = data.get("check", {})
    if not isinstance(says, list) or not all(isinstance(s, str) for s in says):
        raise ValueError("says must be a list of phrases")
    if not isinstance(params, Mapping) or not all(isinstance(v, Mapping) for v in params.values()):
        raise ValueError("each param must be a table, like [params.project]")
    if not isinstance(check, Mapping):
        raise ValueError("check must be a table, like { windows = [...] }")
    return Recipe(
        name=name,
        steps=steps,
        # A phrase that names no task ("continua", learned before task_like) finds nothing.
        says=tuple(str(s) for s in says if task_like(str(s))),
        params=_plain(params),
        check=_plain(check),
        runs=int(data.get("runs", 0) or 0),
        failures=int(data.get("failures", 0) or 0),
    )


def to_toml(recipe: Recipe) -> str:
    doc = tomlkit.document()
    doc["name"] = recipe.name
    doc["says"] = list(recipe.says)
    if recipe.check:
        check = tomlkit.inline_table()
        check.update(_plain(recipe.check))
        doc["check"] = check
    doc["runs"] = recipe.runs
    doc["failures"] = recipe.failures
    if recipe.params:
        params = tomlkit.table(is_super_table=True)
        for key, spec in recipe.params.items():
            t = tomlkit.table()
            t.update(_plain(spec))
            params[key] = t
        doc["params"] = params
    steps = tomlkit.aot()
    for step in recipe.steps:
        ((tool, args),) = step.items()
        t = tomlkit.table()
        inline = tomlkit.inline_table()
        inline.update(_plain(args))
        t[tool] = inline
        steps.append(t)
    doc["steps"] = steps
    return tomlkit.dumps(doc)


def _acting(tool: str, args: Mapping[str, Any]) -> bool:
    """A step that does something when replayed. Reads only fed Claude's next choice, and a
    recipe run returns no step output, so they are left out."""
    if tool == "run":
        return bool(args.get("changes"))
    if tool == "terminal":
        return str(args.get("action", "")) not in ("read", "list") or bool(args.get("command"))
    return tool in ("open", "act")


def from_turn(request: str, calls: Sequence[tuple[str, Mapping[str, Any], bool]]) -> Recipe | None:
    """The recipe a turn that worked teaches by itself (plan 912): its acting tool calls
    that worked, in order, with the request as the phrase that finds it again.

    ``calls`` are (tool, args, ok). None when the turn is not a task with several steps
    or already used or saved a recipe. Steps chosen after reading someone else's text
    are kept: on a run they go through policy again, and any step above opening and
    reading shows the whole list in one question first (tools/recipe.py).

    ponytail: no params and no check; the steps replay the same values, and the run
    counts as worked when every step did. Claude's own ``recipe save`` adds both."""
    if len(calls) < LEARN_MIN_CALLS or not task_like(request):
        return None
    if any(tool == "recipe" for tool, _a, _ok in calls):
        return None
    steps = [
        {tool: {k: v for k, v in args.items() if v is not None}}
        for tool, args, ok in calls
        if ok and _acting(tool, args)
    ]
    if not steps:
        return None
    name = recipe_name(" ".join(task_words(request)[:6])) or "task"
    return Recipe(name=name, steps=steps, says=(request.strip(),))


_PLACEHOLDER = re.compile(r"\\\{([A-Za-z_][A-Za-z0-9_]*)\\\}")  # "{name}" after re.escape
_END = " .!?;"


def _folded(request: str) -> tuple[str, list[int]]:
    """``request`` with collapsed spaces, folded char by char, and where each folded char
    came from (so a param's value keeps its case and accents)."""
    from linux_jarvis.memory.keywords import fold

    plain = " ".join(request.split()).strip(_END)
    out: list[str] = []
    at: list[int] = []
    for i, ch in enumerate(plain):
        for c in fold(ch):
            out.append(c)
            at.append(i)
    return "".join(out), at


def _pattern(phrase: str, names: Mapping[str, str]) -> tuple[str, set[str]]:
    """Regex of a folded ``says`` phrase: each ``{param}`` of ``names`` takes any words."""
    used: set[str] = set()

    def group(m: re.Match[str]) -> str:
        key = m[1].lower()
        if key not in names:
            return re.escape("{" + m[1] + "}")
        ref = f"(?P={key})" if key in used else f"(?P<{key}>.+?)"
        used.add(key)
        return ref

    return _PLACEHOLDER.sub(group, re.escape(_folded(phrase)[0])), used


def exact(request: str, recipes: Sequence[Recipe]) -> tuple[Recipe, dict[str, str]] | None:
    """The recipe in use with a ``says`` phrase equal to ``request`` (case, accents, spaces
    and end punctuation aside), and the param values it gives. A ``{param}`` in a phrase
    takes any words. None when nothing matches or a param would stay empty.

    Not the fuzzy ``match``: core runs this recipe before asking Claude (plan 1635), and a
    learned recipe replays its old values, so only the same words may run it."""
    plain = " ".join(request.split()).strip(_END)
    folded, at = _folded(request)
    if not folded or not task_like(request):
        return None
    for recipe in recipes:
        if recipe.retired:
            continue
        names = {k.lower(): k for k in recipe.params}
        for phrase in recipe.says:
            pattern, used = _pattern(phrase, names)
            found = re.fullmatch(pattern, folded)
            if found is None:
                continue
            values = {k: str(spec.get("default", "")) for k, spec in recipe.params.items()}
            for key in used:
                start, end = found.span(key)
                values[names[key]] = plain[at[start] : at[end - 1] + 1].strip()
            if all(v.strip() for v in values.values()):
                return recipe, values
    return None


class RecipeFiles:
    """The recipes directory plus the ``recipe_runs`` table. Synchronous, one thread."""

    def __init__(self, root: Path, conn: sqlite3.Connection) -> None:
        self.root = root
        self.conn = conn
        self.errors: dict[str, str] = {}  # file -> what is wrong (status, doctor)
        self.last_run_id: int | None = None  # recipe_runs row of the last record_run

    def path(self, name: str) -> Path:
        return self.root / f"{recipe_name(name)}.toml"

    def load(self, path: Path) -> Recipe:
        try:
            data = tomlkit.parse(path.read_text(encoding="utf-8"))
            recipe = validate(data, name=str(data.get("name") or path.stem))
        except (OSError, TOMLKitError, ValueError, TypeError) as exc:
            self.errors[path.name] = str(exc)
            raise text.error("bad_recipe", path=path, detail=str(exc)) from exc
        self.errors.pop(path.name, None)
        return replace(recipe, name=path.stem)

    def get(self, name: str) -> Recipe | None:
        path = self.path(name)
        if not path.is_file():
            return None
        return self.load(path)

    def all(self) -> list[Recipe]:
        out: list[Recipe] = []
        seen: set[str] = set()
        for path in sorted(self.root.glob("*.toml")):
            seen.add(path.name)
            try:
                out.append(self.load(path))
            except Exception as exc:  # one bad file never hides the others
                log.warning("recipe %s skipped: %s", path.name, exc)
        for gone in set(self.errors) - seen:
            self.errors.pop(gone, None)
        return out

    def _write(self, recipe: Recipe) -> None:
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = self.path(recipe.name)
        tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(to_toml(recipe))
        os.replace(tmp, path)

    def save(self, recipe: Recipe, *, says: Sequence[str] = ()) -> Recipe:
        """Save (or redo) a recipe. Redoing keeps the count of runs and clears the failures."""
        name = recipe_name(recipe.name)
        if not name:
            raise ValueError("the recipe needs a name")
        validate(
            {
                "steps": list(recipe.steps),
                "says": list(recipe.says),
                "params": dict(recipe.params),
                "check": dict(recipe.check),
            },
            name=name,
        )
        check_secrets(to_toml(recipe))
        old = self.get(name) if self.path(name).is_file() else None
        phrases = list(dict.fromkeys([*(old.says if old else ()), *recipe.says, *says]))
        new = replace(
            recipe,
            name=name,
            says=tuple(p for p in phrases if task_like(p)),
            runs=old.runs if old else recipe.runs,
            failures=0,
        )
        self._write(new)
        return new

    def delete(self, name: str) -> bool:
        path = self.path(name)
        if not path.is_file():
            return False
        path.unlink()
        return True

    def record_run(self, name: str, *, ok: bool, ms: int, trips: int, now: float | None = None) -> Recipe:
        """Count a run in the file (runs; failures in a row) and in ``recipe_runs``."""
        path = self.path(name)
        doc = tomlkit.parse(path.read_text(encoding="utf-8"))
        if ok:
            doc["runs"] = int(doc.get("runs", 0) or 0) + 1
            doc["failures"] = 0
        else:
            doc["failures"] = int(doc.get("failures", 0) or 0) + 1
        tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(tomlkit.dumps(doc))
        os.replace(tmp, path)
        cur = self.conn.execute(
            "INSERT INTO recipe_runs (recipe, at, ok, ms, trips) VALUES (?, ?, ?, ?, ?)",
            (path.stem, now or time.time(), 1 if ok else 0, ms, trips if trips >= 0 else None),
        )
        self.last_run_id = cur.lastrowid
        return self.load(path)

    def set_trips(self, run_ids: Sequence[int], trips: int) -> None:
        self.conn.executemany("UPDATE recipe_runs SET trips = ? WHERE id = ?", [(trips, i) for i in run_ids])

    def match(self, request: str) -> tuple[Recipe, float] | None:
        """The recipe in use whose ``says`` phrase best matches ``request``, scored on their
        distinctive words (``task_words``): shared path parts or fillers make no match. The
        name stands in for the phrases of a recipe without any."""
        if not task_like(request):
            return None
        choices: list[tuple[str, Recipe]] = [
            (s, r) for r in self.all() if not r.retired for s in (r.says or (r.name.replace("-", " "),))
        ]
        asked = " ".join(task_words(request))
        req_words = len(asked.split())
        best: tuple[float, Recipe] | None = None
        for said, recipe in choices:
            phrase = " ".join(task_words(said))
            # A one-word request ("ambiente") must not match a three-word phrase, nor a
            # two-word phrase every longer request that holds its words.
            if min(req_words, len(phrase.split())) < 0.6 * max(req_words, len(phrase.split())):
                continue
            score = max(
                fuzz.WRatio(asked, phrase, processor=utils.default_process),
                fuzz.token_set_ratio(asked, phrase, processor=utils.default_process),
            )
            if score >= MATCH_SCORE and (best is None or score > best[0]):
                best = (score, recipe)
        return (best[1], best[0]) if best else None


class RecipeService:
    """``RecipeStore`` for the daemon: the recipe files on the memory worker thread.

    ``turn_text()`` returns the text of the request running now; saving a recipe adds it
    to ``says`` so the same words find the recipe next time. ``turn_id()`` is the turn
    running now: its runs get the turn's trips to Claude when it ends (``fill_trips``).
    Every save passes the vault's secret filter here, on the core loop.
    """

    def __init__(self, memory: Any, turn_text: Any = None, turn_id: Any = None) -> None:
        self._memory = memory  # store.MemoryService
        self._turn_text = turn_text or (lambda: "")
        self._turn_id = turn_id or (lambda: None)
        self._files: RecipeFiles | None = None
        self._runs: dict[int, list[int]] = {}  # turn id -> recipe_runs rows waiting for trips

    @property
    def files(self) -> RecipeFiles:
        if self._files is None:
            core = self._memory.core
            self._files = RecipeFiles(core.files.root / "recipes", core.conn)
        return self._files

    async def get(self, name: str) -> Recipe | None:
        return await self._memory.run(self.files.get, name)

    async def list(self) -> list[Recipe]:
        return await self._memory.run(self.files.all)

    async def save(self, recipe: Recipe, *, from_turn: bool = True) -> Recipe:
        said = (self._turn_text() or "") if from_turn else ""
        self._memory.check(to_toml(recipe), said)
        return await self._memory.run(self.files.save, recipe, says=[said] if said.strip() else [])

    async def delete(self, name: str) -> bool:
        return await self._memory.run(self.files.delete, name)

    async def record_run(self, name: str, *, ok: bool, ms: int, trips: int) -> Recipe:
        def record() -> tuple[Recipe, int | None]:
            return self.files.record_run(name, ok=ok, ms=ms, trips=trips), self.files.last_run_id

        recipe, row = await self._memory.run(record)
        turn = self._turn_id()
        if trips < 0 and row is not None and turn is not None:
            self._runs.setdefault(turn, []).append(row)
            while len(self._runs) > 50:
                self._runs.pop(next(iter(self._runs)))
        return recipe

    async def fill_trips(self, turn_id: int, trips: int | None) -> None:
        """The turn ended: its recipe runs get its count of trips to Claude."""
        rows = self._runs.pop(turn_id, [])
        if rows and trips is not None:
            await self._memory.run(self.files.set_trips, rows, trips)

    async def match(self, request: str) -> tuple[Recipe, float] | None:
        return await self._memory.run(self.files.match, request)
