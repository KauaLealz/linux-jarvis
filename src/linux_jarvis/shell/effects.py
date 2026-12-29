"""Undo and the after-check of commands that change something (plan 1918-1921; C1, C6).

Before a command runs in the write box, ``prepare`` notes what it is about to change:
the old value of a setting, a copy of a file it will overwrite, the files it will
send to the trash. After it ran, ``check`` looks again and says what is true now,
so Jarvis only claims what it saw (C6). The undo payload goes to the action log;
policy's ``jarvis undo`` applies it (format in docs/dev/requests/policy.md):

    {"steps": [{"gsettings": "org.gnome.desktop.interface color-scheme", "value": "'default'"},
               {"restore": "/state/undo/123/0-notes.txt", "to": "/home/ana/notes.txt"},
               {"trash": "/home/ana/new-folder"},
               {"move": "/home/ana/b.txt", "to": "/home/ana/a.txt"},
               {"untrash": "/home/ana/old.txt"},
               {"command": "dconf write /org/gnome/x \"'a'\"", "setting": "dconf /org/gnome/x", "value": "'a'"}]}

Steps are in the order to apply them (last change first). A ``command`` step is the line
that puts a setting other than gsettings back (dconf, xdg-settings, xdg-mime, pactl,
powerprofilesctl, nmcli radio); it runs through ``run`` like the others.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from linux_jarvis.shell import commands, sandbox

#: Files larger than this get no undo copy (the log says so).
MAX_COPY_BYTES = 50 * 1024 * 1024


@dataclass
class Prepared:
    steps: list[dict[str, Any]] = field(default_factory=list)  # undo, in change order
    checks: list[tuple[str, Any]] = field(default_factory=list)  # what to look at afterwards
    notes: list[str] = field(default_factory=list)

    def undo(self, ran_ok: bool) -> dict[str, Any] | None:
        """The undo payload for the changes that really happened (a failed command
        may have done only part of them)."""
        steps = [s for s in reversed(self.steps) if _happened(s)]
        return {"steps": steps, "complete": ran_ok} if steps else None


def _gone(path: str) -> bool:
    p = Path(path)
    return not (p.exists() or p.is_symlink())


def _happened(step: dict[str, Any]) -> bool:
    if "trash" in step:
        return not _gone(step["trash"])
    if "untrash" in step:
        return _gone(step["untrash"])
    if "move" in step:
        return not _gone(step["move"]) and _gone(step["to"])
    return True  # restore copies and old settings are always worth keeping


#: (command that reads the old value, old value -> the line that puts it back or None, label)
SettingQuery = tuple[list[str], Callable[[str], str | None], str]


def setting_queries(argv: list[str]) -> list[SettingQuery]:
    """How to read back and restore the settings ``argv`` changes (plan 1919-1920:
    "configuração guarda o valor antigo"). gsettings has its own step kind."""
    q = shlex.quote
    head = os.path.basename(argv[0]) if argv else ""
    pos = [a for a in argv[1:] if not a.startswith("-")]
    sub, rest = (pos[0], pos[1:]) if pos else ("", [])
    if head == "dconf" and sub in ("write", "reset") and rest and "-f" not in argv:
        key = rest[0]
        return [
            (
                ["dconf", "read", key],
                lambda old: f"dconf write {q(key)} {q(old)}" if old else f"dconf reset {q(key)}",
                f"dconf {key}",
            )
        ]
    if head == "powerprofilesctl" and sub == "set":
        return [
            (
                ["powerprofilesctl", "get"],
                lambda old: f"powerprofilesctl set {q(old)}" if old else None,
                "power profile",
            )
        ]
    if head == "xdg-settings" and sub == "set" and len(rest) >= 2:
        prop = rest[:-1]
        return [
            (
                ["xdg-settings", "get", *prop],
                lambda old: f"xdg-settings set {' '.join(map(q, prop))} {q(old)}" if old else None,
                f"xdg-settings {' '.join(prop)}",
            )
        ]
    if head == "xdg-mime" and sub == "default" and len(rest) >= 2:
        return [
            (
                ["xdg-mime", "query", "default", mime],
                lambda old, mime=mime: f"xdg-mime default {q(old)} {q(mime)}" if old else None,
                f"default app for {mime}",
            )
            for mime in rest[1:]
        ]
    if head == "pactl" and sub in ("set-default-sink", "set-default-source"):
        kind = sub.removeprefix("set-default-")
        return [
            (["pactl", f"get-default-{kind}"], lambda old: f"pactl {sub} {q(old)}" if old else None, f"default {kind}")
        ]
    if head == "pactl" and sub == "set-sink-mute" and rest:
        sink = rest[0]
        return [
            (
                ["pactl", "get-sink-mute", sink],
                lambda old: f"pactl set-sink-mute {q(sink)} {old.split()[-1]}" if old.startswith("Mute:") else None,
                f"mute of {sink}",
            )
        ]
    if head == "pactl" and sub == "set-sink-volume" and rest:
        sink = rest[0]

        def volume(old: str) -> str | None:
            raw = re.findall(r"(\d+) /", old.splitlines()[0] if old else "")  # raw volume of each channel
            return f"pactl set-sink-volume {q(sink)} {' '.join(raw)}" if raw else None

        return [(["pactl", "get-sink-volume", sink], volume, f"volume of {sink}")]
    if head == "nmcli" and sub == "radio" and rest:
        radios = ["wifi", "wwan"] if rest[0] == "all" else [rest[0]]
        return [
            (
                ["nmcli", "radio", r],
                lambda old, r=r: (
                    f"nmcli radio {r} {'on' if old == 'enabled' else 'off'}" if old in ("enabled", "disabled") else None
                ),
                f"{r} radio",
            )
            for r in radios
        ]
    return []


def _gsettings_tree(text: str) -> dict[str, str]:
    """``gsettings list-recursively`` lines -> {"<schema> <key>": value}."""
    found: dict[str, str] = {}
    for line in text.splitlines():
        parts = line.split(" ", 2)
        if len(parts) == 3:
            found[f"{parts[0]} {parts[1]}"] = parts[2]
    return found


def _copy(path: Path, undo_dir: Path, n: int, prep: Prepared) -> None:
    if not path.is_file():
        if path.is_dir():
            prep.notes.append(f"no undo copy of the folder {path}")
        return
    if path.stat().st_size > MAX_COPY_BYTES:
        prep.notes.append(f"{path} is too big for an undo copy")
        return
    undo_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    copy = undo_dir / f"{n}-{path.name}"
    shutil.copy2(path, copy)
    prep.steps.append({"restore": str(copy), "to": str(path)})


async def prepare(command: str, *, cwd: Path, home: Path, undo_root: Path) -> Prepared:
    """Note what ``command`` will change. Reads only, except the undo copies."""
    prep = Prepared()
    undo_dir = undo_root / f"{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}-{time.monotonic_ns() % 10**6}"
    n = 0
    parsed = commands.parse(command)
    piped = False  # this segment runs in a pipe's subshell: its cd changes nothing after it
    for seg in parsed.segments:
        argv, head = seg.argv, seg.head
        in_pipe, piped = piped, seg.op in ("|", "|&")
        if head == "cd" and not (in_pipe or piped):
            where = _cd_target(seg, cwd, home, grouped=any("subshell" in p for p in parsed.problems))
            if where is None:
                prep.notes.append("no after-check or undo past a cd to a folder known only when it runs")
                break
            cwd = where
            continue
        written = [t for red, t in seg.redirects if not red.startswith("<")]
        if head == "tee":
            written += commands.operands(seg.words[1:])[0]
        for target in written:
            if target.expands or target.text.startswith("/dev/"):
                continue
            p = commands.resolve_path(target.text, cwd, home)
            if p.exists():
                _copy(p, undo_dir, n, prep)
                n += 1
            else:
                prep.steps.append({"trash": str(p)})
            prep.checks.append(("exists", p))
        if head == "gsettings" and len(argv) >= 4 and argv[1] in ("set", "reset"):
            schema, key = argv[2], argv[3]
            code, old = await sandbox.capture(["gsettings", "get", schema, key])
            if code == 0:
                prep.steps.append({"gsettings": f"{schema} {key}", "value": old})
                prep.checks.append(("gsettings", (schema, key, old)))
            else:
                prep.notes.append(f"could not read the old value of {schema} {key}")
        elif head == "gsettings" and argv[1:2] == ["reset-recursively"] and len(argv) >= 3:
            code, old = await sandbox.capture(["gsettings", "list-recursively", argv[2]])
            if code == 0:
                before = _gsettings_tree(old)
                steps = [{"gsettings": k, "value": v} for k, v in before.items()]
                prep.steps.extend(steps)
                prep.checks.append(("gsettings_tree", (argv[2], before, steps)))
            else:
                prep.notes.append(f"could not read the old values of {argv[2]}")
        elif queries := setting_queries(argv):
            for query, restore, label in queries:
                code, old = await sandbox.capture(query)
                line = restore(old) if code == 0 else None
                if line is None:
                    prep.notes.append(f"could not read the old value of {label}: no undo for it")
                    continue
                prep.steps.append({"command": line, "setting": label, "value": old})
                prep.checks.append(("setting", (query, label, old)))
        elif head == "gio" and argv[1:2] == ["trash"] and "--restore" not in argv and "--list" not in argv:
            ops, _ = commands.operands(seg.words[2:])
            for w in ops:
                for p in commands.expand(w, cwd, home):
                    if p.exists() or p.is_symlink():
                        prep.steps.append({"untrash": str(p)})
                        prep.checks.append(("gone", p))
        elif head in ("cp", "mv"):
            shape = commands.copy_targets(seg, cwd, home)
            if shape is None:
                continue
            sources, targets, _ = shape
            for src, dst in zip(sources, targets, strict=True):
                if dst.exists():
                    _copy(dst, undo_dir, n, prep)
                    n += 1
                if head == "mv":
                    prep.steps.append({"move": str(dst), "to": str(src)})
                    prep.checks.append(("gone", src))
                elif not dst.exists():
                    prep.steps.append({"trash": str(dst)})
                prep.checks.append(("exists", dst))
        elif head == "sed":
            for w in sed_in_place_files(seg.words[1:]):
                p = commands.resolve_path(w.text, cwd, home)
                if not w.expands and p.is_file():
                    _copy(p, undo_dir, n, prep)
                    n += 1
        elif head in ("mkdir", "touch"):
            ops, _ = commands.operands(seg.words[1:])
            for w in ops:
                if w.expands:
                    continue
                p = commands.resolve_path(w.text, cwd, home)
                if not p.exists():
                    prep.steps.append({"trash": str(p)})
                prep.checks.append(("exists", p))
    return prep


def _cd_target(seg: commands.Segment, cwd: Path, home: Path, *, grouped: bool) -> Path | None:
    """The folder a ``cd`` moves the rest of the line to; None when only running tells
    (``cd $d``, ``cd -``, or a cd inside ``( )`` whose effect ends with the group)."""
    ops, _ = commands.operands(seg.words[1:])
    if grouped or len(ops) > 1 or (ops and (ops[0].expands or ops[0].globs or ops[0].text == "-")):
        return None
    return commands.resolve_path(ops[0].text, cwd, home) if ops else home


def sed_in_place_files(words: list[commands.Word]) -> list[commands.Word]:
    """The files ``sed -i`` edits in place (``sed -i 's/a/b/' f``, ``sed -Ei.bak -e x f g``);
    none without -i. The first operand is the script unless -e or -f gave one."""
    in_place = script_given = done = False
    files: list[commands.Word] = []
    rest = iter(words)
    for w in rest:
        text = w.text
        if done or text == "-" or not text.startswith("-"):
            files.append(w)
        elif text == "--":
            done = True
        elif text.startswith("--"):
            in_place = in_place or text.startswith("--in-place")
            if text.startswith(("--expression", "--file")):
                script_given = True
                if "=" not in text:
                    next(rest, None)
        else:
            for k, c in enumerate(text[1:]):
                if c == "i":  # what follows is the backup suffix
                    in_place = True
                    break
                if c in "ef":  # what follows, or the next word, is the script
                    script_given = True
                    if k == len(text) - 2:
                        next(rest, None)
                    break
    if not in_place:
        return []
    return files if script_given else files[1:]


async def check(prep: Prepared) -> list[str]:
    """Look at the system again and describe what is true now (C6)."""
    lines: list[str] = []
    for kind, what in prep.checks:
        if kind == "exists":
            lines.append(f"{what} {'exists' if what.exists() else 'does NOT exist'}")
        elif kind == "gone":
            lines.append(f"{what} {'is gone' if not (what.exists() or what.is_symlink()) else 'is STILL there'}")
        elif kind == "gsettings":
            schema, key, old = what
            code, now = await sandbox.capture(["gsettings", "get", schema, key])
            if code == 0:
                lines.append(f"{schema} {key} is now {now} (was {old})")
            else:
                lines.append(f"could not read {schema} {key} back")
        elif kind == "setting":
            query, label, old = what
            code, now = await sandbox.capture(query)
            lines.append(f"{label} is now {now} (was {old})" if code == 0 else f"could not read {label} back")
        elif kind == "gsettings_tree":
            schema, before, steps = what
            code, now = await sandbox.capture(["gsettings", "list-recursively", schema])
            if code == 0:
                after = _gsettings_tree(now)
                # Undo only the keys the reset really changed.
                for step in steps:
                    if after.get(step["gsettings"]) == step["value"]:
                        prep.steps.remove(step)
                changed = sum(after.get(k) != v for k, v in before.items())
                lines.append(f"{changed} keys of {schema} changed")
            else:
                lines.append(f"could not read {schema} back")
    return lines + prep.notes
