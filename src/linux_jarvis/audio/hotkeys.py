"""Super+J -> ``jarvis talk``, Super+Shift+J -> ``jarvis stop`` as GNOME custom shortcuts.

Plan 2200-2203 and product 612-613: both are ordinary GNOME custom shortcuts the user
can change in Ubuntu's settings. The installer (K28) calls ``install``; ``restore`` takes
Jarvis's two entries out on uninstall and keeps every other shortcut, including ones the
user added after installing. Nothing here runs on its own: the daemon never changes
GSettings.

``Runner`` runs one ``gsettings`` argv and returns stdout; tests pass a fake.
"""

from __future__ import annotations

import ast
import shutil
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from linux_jarvis import brand

SCHEMA = "org.gnome.settings-daemon.plugins.media-keys"
LIST_KEY = "custom-keybindings"
ITEM_SCHEMA = "org.gnome.settings-daemon.plugins.media-keys.custom-keybinding"
BASE = "/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings"

Runner = Callable[[Sequence[str]], str]


def gsettings(argv: Sequence[str]) -> str:
    out = subprocess.run(["gsettings", *argv], check=True, capture_output=True, text=True, timeout=5)
    return out.stdout.strip()


@dataclass(frozen=True)
class Binding:
    id: str  # path segment: "jarvis-talk"
    name: str
    command: str
    keys: str  # GTK accelerator, "<Super>j"

    @property
    def path(self) -> str:
        return f"{BASE}/{self.id}/"


def bindings(talk: str = "<Super>j", stop: str = "<Super><Shift>j", *, exe: str | None = None) -> list[Binding]:
    exe = exe or shutil.which(brand.SLUG) or brand.SLUG
    return [
        Binding(f"{brand.SLUG}-talk", f"{brand.NAME}: talk", f"{exe} talk", talk),
        Binding(f"{brand.SLUG}-stop", f"{brand.NAME}: stop", f"{exe} stop", stop),
    ]


def _parse_list(text: str) -> list[str]:
    text = text.strip()
    if text.startswith("@as"):
        text = text[3:].strip()
    try:
        value = ast.literal_eval(text) if text else []
    except (ValueError, SyntaxError):
        return []
    return [str(v) for v in value]


def _format_list(paths: Sequence[str]) -> str:
    return "[" + ", ".join(repr(p) for p in paths) + "]"


def install(
    run: Runner = gsettings, *, talk: str = "<Super>j", stop: str = "<Super><Shift>j", exe: str | None = None
) -> list[str]:
    """Add (or update) both shortcuts. Returns the list as it was before (for the log)."""
    before = _parse_list(run(["get", SCHEMA, LIST_KEY]))
    wanted = bindings(talk, stop, exe=exe)
    paths = before + [b.path for b in wanted if b.path not in before]
    for b in wanted:
        where = f"{ITEM_SCHEMA}:{b.path}"
        run(["set", where, "name", b.name])
        run(["set", where, "command", b.command])
        run(["set", where, "binding", b.keys])
    if paths != before:
        run(["set", SCHEMA, LIST_KEY, _format_list(paths)])
    return before


def restore(run: Runner = gsettings) -> None:
    """Remove Jarvis's shortcuts. The list is read again now, so shortcuts the user added
    after ``install`` stay."""
    for b in bindings():
        where = f"{ITEM_SCHEMA}:{b.path}"
        for key in ("name", "command", "binding"):
            run(["reset", where, key])
    now = _parse_list(run(["get", SCHEMA, LIST_KEY]))
    kept = [p for p in now if not p.startswith(f"{BASE}/{brand.SLUG}-")]
    if kept != now:
        run(["set", SCHEMA, LIST_KEY, _format_list(kept)])


def installed(run: Runner = gsettings) -> bool:
    """Read-only: both shortcuts are in the list (for jarvis doctor)."""
    paths = _parse_list(run(["get", SCHEMA, LIST_KEY]))
    return all(b.path in paths for b in bindings())
