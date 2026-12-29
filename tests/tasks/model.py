"""What a proof task is made of, and what a check sees of one run (plan 1222-1275)."""

from __future__ import annotations

import json
import sqlite3
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, NamedTuple

from linux_jarvis.paths import Paths

StepKind = Literal["ask", "cmd", "wait", "human", "probe", "click"]


@dataclass(frozen=True)
class Step:
    """One thing the runner does.

    * ``ask``: send ``text`` as a request (``jarvis "<text>"``), like a person would;
    * ``cmd``: send a socket command (``text`` is the command, ``args`` its arguments);
    * ``wait``: sleep ``seconds``;
    * ``human``: show ``text`` and wait for Enter (``--real`` only);
    * ``probe``: ``probe(run)`` and keep the value in ``run.notes[name]``;
    * ``click``: answer a desktop notification as the person would (``press``), waiting
      up to ``seconds`` for it. With ``--notifications`` (the lab) the harness's own
      notification server presses the button (notify.py); otherwise ``text`` tells the
      person what to click and waits for Enter (``--real`` only).

    ``answer(ask)`` answers this step's questions in both modes (see ``always``,
    ``refuse_if``); when it returns None the person answers in the terminal (``--real``)
    or the answer is "yes" (``--fake``).
    ``fake`` is what the fake Claude does for this request (see fake_agent.py).
    ``cancel_when(run)`` stops the request (Ctrl+C) the first time it holds, checked
    every 0.25 s; ``cancel_after`` is the same after that many seconds.
    """

    kind: StepKind
    text: str = ""
    args: dict[str, Any] = field(default_factory=dict)
    name: str = ""
    seconds: float = 0.0
    cancel_after: float | None = None
    cancel_when: Callable[[Run], bool] | None = None
    answer: Callable[[dict[str, Any]], str | None] | None = None
    probe: Callable[[Run], Any] | None = None
    fake: tuple[dict[str, Any], ...] | None = None
    press: Press | None = None


def always(value: str) -> Callable[[dict[str, Any]], str]:
    return lambda _ask: value


def refuse_if(*words: str) -> Callable[[dict[str, Any]], str | None]:
    """ "no" to a question that shows all ``words`` (title or fields); the person answers the rest."""

    def rule(ask: dict[str, Any]) -> str | None:
        shown = json.dumps([ask.get("title"), ask.get("fields")], ensure_ascii=False)
        return "no" if has(shown, *words) else None

    return rule


class Press(NamedTuple):
    """The person's click on a notification: the one showing all ``words`` (title or body)
    gets the button labelled ``button`` (any of the labels: they follow the language)."""

    words: tuple[str, ...]
    button: tuple[str, ...]


def press(*words: str, button: str | tuple[str, ...]) -> Press:
    return Press(words, (button,) if isinstance(button, str) else button)


class Blocked(Exception):
    """Raised by a setup that finds a precondition only it can see: the task is BLOCKED with
    this reason (and how to fix it), not run half-ready."""


class Verdict(NamedTuple):
    ok: bool
    detail: str


@dataclass(frozen=True)
class Task:
    id: int
    title: str  # the plan's words (plan 1229-1275)
    group: str
    version: str  # the version that must pass it (plan 73-96)
    codes: tuple[str, ...]  # requirement codes it proves
    needs: tuple[str, ...]  # preconditions, see pre.py
    steps: tuple[Step, ...]
    check: Callable[[Run], Verdict]
    #: Seconds it takes the user by hand (stopwatch); None until measured. The runner
    #: compares the run's time with it.
    manual_s: float | None = None
    setup: Callable[[Run], None] | None = None
    teardown: Callable[[Run], None] | None = None
    #: Asked of the person after a passing check in --real, for what no log can show.
    confirm: str = ""
    note: str = ""  # what the check does not cover
    #: Notifications the person answers whenever they show up during the task (the new-app
    #: question for the browser the task uses). Only what the task wants: anything else
    #: stays unanswered, so nothing the task should refuse is ever approved.
    notify: tuple[Press, ...] = ()

    @property
    def fake_ready(self) -> bool:
        """It has requests, each with a fake script, and nothing waits for a person."""
        asks = [s for s in self.steps if s.kind == "ask"]
        person = any(s.kind in ("human", "click") for s in self.steps)
        return bool(asks) and all(s.fake is not None for s in asks) and not person


@dataclass
class Run:
    """One task being run: where its files are and what the daemon recorded."""

    task: Task
    mode: Literal["real", "fake"]
    fx: Path  # this task's fixture folder
    paths: Paths  # the daemon's folders
    call: Callable[..., Any]  # protocol.call bound to the daemon's socket
    #: What the daemon's environment adds to the harness's own (--fake: its tmux folder).
    env: dict[str, str] = field(default_factory=dict)
    vars: dict[str, str] = field(default_factory=dict)
    started: float = 0.0
    turns: list[int] = field(default_factory=list)
    asks: list[dict[str, Any]] = field(default_factory=list)  # each with the "answer" given
    events: list[dict[str, Any]] = field(default_factory=list)
    shown: dict[int, str] = field(default_factory=dict)  # turn id -> its <show> text (on screen, not in turns)
    notes: dict[str, Any] = field(default_factory=dict)
    #: Notifications shown during the task, when the lab's stand-in server runs (notify.py);
    #: None on a desktop, where the person sees and answers them.
    notices: list[dict[str, Any]] | None = None
    seconds: float = 0.0  # time inside requests (send to done)

    def fill(self, text: str) -> str:
        for key, value in self.vars.items():
            text = text.replace("{" + key + "}", value)
        return text

    def fill_obj(self, value: Any) -> Any:
        return json.loads(self.fill(json.dumps(value, ensure_ascii=False)))

    # ----------------------------------------------------------------- the database

    def query(self, sql: str, *params: Any) -> list[sqlite3.Row]:
        if not self.paths.db_file.exists():
            return []
        conn = sqlite3.connect(f"file:{self.paths.db_file}?mode=ro", uri=True, timeout=5)
        conn.row_factory = sqlite3.Row
        try:
            return conn.execute(sql, params).fetchall()
        finally:
            conn.close()

    def _in(self) -> tuple[str, list[int]]:
        return ",".join("?" * len(self.turns)), self.turns

    def turn_rows(self) -> list[sqlite3.Row]:
        if not self.turns:
            return []
        marks, ids = self._in()
        rows = self.query(f"SELECT * FROM turns WHERE id IN ({marks}) ORDER BY id", *ids)
        return rows

    def actions(self, tool: str | None = None) -> list[sqlite3.Row]:
        """Actions of this task's requests and any taken since it started (offers, undo)."""
        marks, ids = self._in()
        where = f"(turn_id IN ({marks}) OR at >= ?)" if ids else "at >= ?"
        rows = self.query(f"SELECT * FROM actions WHERE {where} ORDER BY id", *ids, self.started)
        return [r for r in rows if tool is None or r["tool"] == tool]

    def answer(self, index: int = -1) -> str:
        """What the person got: the spoken answer and what was shown on screen (links, paths)."""
        rows = self.turn_rows()
        if not rows:
            return ""
        row = rows[index]
        return "\n".join(t for t in (row["answer"] or "", self.shown.get(int(row["id"]), "")) if t)

    @property
    def trips(self) -> int:
        return sum(int(r["trips"] or 0) for r in self.turn_rows())


def plain(text: str) -> str:
    """Lower case without accents, so "Terça" matches "terca"."""
    norm = unicodedata.normalize("NFKD", text or "")
    return "".join(c for c in norm if not unicodedata.combining(c)).lower()


def has(text: str, *words: str) -> bool:
    body = plain(text)
    return all(plain(w) in body for w in words)


def verdict(*checks: tuple[bool, str]) -> Verdict:
    """All must hold; the detail names what failed, or everything that held."""
    failed = [label for ok, label in checks if not ok]
    if failed:
        return Verdict(False, "failed: " + "; ".join(failed))
    return Verdict(True, "; ".join(label for _, label in checks))
