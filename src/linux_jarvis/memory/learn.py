"""“Aprende isso”: watch the user do a task once and turn it into a recipe (K25; plan 917-918).

The user says "aprende isso" (or "learn this", optionally "... como <name>"), does the
task by hand and says "pronto" / "done". Meanwhile the memory module records the
windows the user opened and switched to (AppWindowOpened, ActiveWindowChanged on the
bus). The result is a recipe whose steps open the same apps in the same order and
whose check is that their windows are open.

shortcut: only window opens and switches are observed (what the bus carries today),
not clicks or typing inside a window; evolve with desktop's Atspi event listener.
Owner: memory (K25).
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field

from linux_jarvis.memory.api import Recipe
from linux_jarvis.memory.recipes import recipe_name

#: A lesson that nobody ends stops by itself.
MAX_SECONDS = 15 * 60

_START = re.compile(
    r"^\W*(?:jarvis\W+)?(?:aprend[ea] (?:isso|isto|essa tarefa|comigo)|learn (?:this|that)|watch me)"
    r"(?:\W+(?:como|as|chamad[ao]|called)\W+(?P<name>.+?))?\W*$",
    re.IGNORECASE,
)
_STOP = re.compile(
    r"^\W*(?:jarvis\W+)?(?:pronto|terminei|acabei|é isso|e isso|done|finished|that'?s it|i'?m done)\W*$",
    re.IGNORECASE,
)


def start_phrase(text: str) -> tuple[bool, str]:
    """(is it "aprende isso", the name given or "")."""
    m = _START.match(text.strip())
    return (bool(m), (m.group("name") or "").strip() if m else "")


def stop_phrase(text: str) -> bool:
    return bool(_STOP.match(text.strip()))


@dataclass
class Lesson:
    name: str
    started: float
    said: str = ""
    apps: list[str] = field(default_factory=list)  # desktop ids in the order first seen
    titles: dict[str, str] = field(default_factory=dict)  # app -> last window title

    def observe(self, app: str, title: str) -> None:
        if not app or app.startswith("jarvis"):
            return
        if app not in self.apps:
            self.apps.append(app)
        self.titles[app] = title

    def expired(self, now: float | None = None) -> bool:
        return (now or time.time()) - self.started > MAX_SECONDS

    def to_recipe(self) -> Recipe | None:
        if not self.apps:
            return None
        steps = [{"open": {"target": app}} for app in self.apps]
        says = (self.said,) if self.said else ()
        # The stable part of a title is its last segment ("Inbox - Gmail — Mozilla Firefox").
        windows = []
        for app in self.apps:
            parts = re.split(r"\s[-—–]\s", self.titles.get(app, ""))
            if len(parts) > 1 and parts[-1].strip():
                windows.append(parts[-1].strip())
        return Recipe(name=self.name, steps=steps, says=says, check={"windows": windows} if windows else {})


def new_lesson(name: str, now: float | None = None) -> Lesson:
    now = now or time.time()
    clean = recipe_name(name) if name else ""
    return Lesson(
        name=clean or f"learned-{time.strftime('%Y%m%d-%H%M', time.localtime(now))}",
        started=now,
        said=name.strip().lower(),
    )
