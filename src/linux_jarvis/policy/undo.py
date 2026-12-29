"""``jarvis undo``: put the last change back (P7, plan 1919-1921).

The tool that made a change hands an undo payload to the log (``Outcome.undo``). The
payload kinds this module understands::

    {"kind": "restore", "copy": "$state/undo/17-notes.txt", "path": "/home/me/notes.txt"}
    {"restore": "$state/undo/17-notes.txt", "to": "/home/me/notes.txt"}   # same, shell form
    {"kind": "move", "from": "/home/me/b.txt", "to": "/home/me/a.txt"}    # moved a -> b
    {"kind": "trash", "path": "/home/me/old.txt"}                        # sent to the trash
    {"kind": "config", "key": "watch.interval", "old": "1m"}             # config.toml
    {"kind": "gsettings", "schema": "org.gnome...", "key": "...", "old": "'value'"}
    {"steps": [...], "complete": true}                                   # shell's run

The shell's ``steps`` (``shell/effects.py``) are applied in order, each as one command
through the ``run`` tool, so policy and the sandbox still guard every step (a file that
runs on its own stays sensitive)::

    {"gsettings": "org.gnome.desktop.interface color-scheme", "value": "'default'"}
    {"restore": "$state/undo/<id>/0-notes.txt", "to": "/home/me/notes.txt"}
    {"trash": "/home/me/new-folder"}                  # it was created by the command
    {"move": "/home/me/new/a.txt", "to": "/home/me/a.txt"}
    {"untrash": "/home/me/old.txt"}
    {"command": "powerprofilesctl set balanced", "setting": "...", "value": "balanced"}

A ``command`` step (dconf, xdg-settings, pactl, nmcli radio, ...) is the whole line
that puts the old value back; it is classified and asked like any other command.

A sent message has no payload: the log says "no undo". A forgotten memory item has none
either (forgetting deletes every copy). Edit copies must live in the state undo dir.
Owner: policy (K04).
"""

from __future__ import annotations

import asyncio
import os
import shlex
import shutil
import tempfile
import urllib.parse
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any

from linux_jarvis import errors
from linux_jarvis.config import Config
from linux_jarvis.i18n import t
from linux_jarvis.paths import Paths
from linux_jarvis.policy import text as _text  # noqa: F401 - registers the strings

Runner = Callable[[list[str]], Awaitable[int]]
#: Runs one command line through the ``run`` tool: (it worked, what went wrong).
Shell = Callable[[str], Awaitable[tuple[bool, str]]]


def _fail(code: str, **params: object) -> errors.JarvisError:
    return errors.JarvisError(
        t(f"policy.undo.{code}.what", **params), t(f"policy.undo.{code}.fix", **params), code=f"undo_{code}"
    )


async def _run(argv: list[str]) -> int:
    proc = await asyncio.create_subprocess_exec(
        *argv, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL
    )
    return await asyncio.wait_for(proc.wait(), 10)


def _inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
    except ValueError:
        return False
    return True


def kind_of(payload: Mapping[str, Any]) -> str:
    if "kind" in payload:
        return str(payload["kind"])
    if "restore" in payload:
        return "restore"
    if "steps" in payload:
        return "steps"
    return "unknown"


def _restore(payload: Mapping[str, Any], p: Paths) -> str:
    copy = Path(str(payload.get("copy") or payload.get("restore")))
    target = Path(str(payload.get("path") or payload.get("to"))).expanduser()
    if not _inside(copy, p.undo_dir):
        raise _fail("bad_copy", path=copy)
    if not copy.is_file():
        raise _fail("copy_gone", path=copy)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.", suffix=".undo")
    os.close(fd)
    try:
        shutil.copy2(copy, tmp)
        os.replace(tmp, target)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return t("policy.undo.restored", path=target)


def _move(payload: Mapping[str, Any]) -> str:
    current = Path(str(payload["from"])).expanduser()
    original = Path(str(payload["to"])).expanduser()
    if original.exists():
        raise _fail("taken", path=original)
    if not current.exists():
        raise _fail("missing", path=current)
    original.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(current, original)
    return t("policy.undo.moved", path=original)


def trash_dir(env: Mapping[str, str] | None = None) -> Path:
    env = os.environ if env is None else env
    data = env.get("XDG_DATA_HOME") or str(Path(env.get("HOME") or Path.home()) / ".local/share")
    return Path(data) / "Trash"


def _trash_info(original: Path, trash: Path) -> Path:
    """Freedesktop trash: the newest .trashinfo whose Path= is the original file."""
    best: tuple[str, Path] | None = None
    for info in (trash / "info").glob("*.trashinfo"):
        fields: dict[str, str] = {}
        for raw in info.read_text(encoding="utf-8", errors="replace").splitlines():
            key, sep, value = raw.partition("=")
            if sep:
                fields[key.strip()] = value.strip()
        if Path(urllib.parse.unquote(fields.get("Path", ""))) == original:
            stamp = fields.get("DeletionDate", "")
            if best is None or stamp > best[0]:
                best = (stamp, info)
    if best is None:
        raise _fail("not_in_trash", path=original)
    return best[1]


def _untrash(payload: Mapping[str, Any], trash: Path) -> str:
    original = Path(str(payload["path"])).expanduser()
    if original.exists():
        raise _fail("taken", path=original)
    info = _trash_info(original, trash)
    stored = trash / "files" / info.name.removesuffix(".trashinfo")
    original.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(stored, original)
    info.unlink(missing_ok=True)
    return t("policy.undo.untrashed", path=original)


def _config(payload: Mapping[str, Any], p: Paths) -> str:
    cfg = Config.load(p.config_file)
    key = str(payload["key"])
    try:
        cfg.set(key, payload["old"])
    except (KeyError, ValueError) as exc:
        raise _fail("config", key=key, detail=exc) from exc
    cfg.save()
    return t("policy.undo.config", key=key, value=payload["old"])


def step_command(step: Mapping[str, Any], p: Paths, trash: Path) -> str:
    """The command line for one of shell's undo steps. Checks what it can first, so a
    step that would overwrite or use a copy from elsewhere never runs."""
    q = shlex.quote
    if "gsettings" in step:  # "<schema> <key>", value in GVariant text
        return " ".join(["gsettings", "set", *map(q, str(step["gsettings"]).split()), q(str(step["value"]))])
    if "restore" in step:
        copy = Path(str(step["restore"]))
        if not _inside(copy, p.undo_dir):
            raise _fail("bad_copy", path=copy)
        if not copy.is_file():
            raise _fail("copy_gone", path=copy)
        return f"cp -pf -- {q(str(copy))} {q(str(step['to']))}"
    if "trash" in step:
        return f"gio trash {q(str(step['trash']))}"
    if "move" in step:
        original = Path(str(step["to"]))
        if original.exists():
            raise _fail("taken", path=original)
        return f"mv -n -- {q(str(step['move']))} {q(str(original))}"
    if "untrash" in step:
        original = Path(str(step["untrash"]))
        if original.exists():
            raise _fail("taken", path=original)
        name = _trash_info(original, trash).name.removesuffix(".trashinfo")
        return f"gio trash --restore {q('trash:///' + urllib.parse.quote(name))}"
    if "command" in step:  # a setting other than gsettings, already quoted (shell/effects.py setting_queries)
        return str(step["command"])
    raise _fail("unknown", kind=", ".join(step) or "?")


async def _steps(payload: Mapping[str, Any], p: Paths, shell: Shell, trash: Path) -> str:
    steps = list(payload.get("steps") or [])
    if not steps:
        raise _fail("none")
    for i, step in enumerate(steps):
        try:
            worked, detail = await shell(step_command(step, p, trash))
        except errors.JarvisError as exc:
            if i == 0:
                raise
            worked, detail = False, exc.what
        if not worked:
            raise _fail("step", done=i, total=len(steps), detail=detail)
    return t("policy.undo.steps" if payload.get("complete", True) else "policy.undo.steps_partial", n=len(steps))


async def undo(
    payload: Mapping[str, Any] | None,
    *,
    paths: Paths,
    run: Runner = _run,
    shell: Shell | None = None,
    trash: Path | None = None,
) -> str:
    """Undo one action. Returns what was put back; raises JarvisError (what + fix)."""
    if not payload:
        raise _fail("none")
    kind = kind_of(payload)
    try:
        if kind == "restore":
            return _restore(payload, paths)
        if kind == "move":
            return _move(payload)
        if kind == "trash":
            return _untrash(payload, trash or trash_dir())
        if kind == "config":
            return _config(payload, paths)
        if kind == "gsettings":
            argv = ["gsettings", "set", str(payload["schema"]), str(payload["key"]), str(payload["old"])]
            if await run(argv) != 0:
                raise _fail("gsettings", key=payload["key"])
            return t("policy.undo.config", key=payload["key"], value=payload["old"])
        if kind == "steps":
            if shell is None:
                raise errors.not_built("feature.shell")
            return await _steps(payload, paths, shell, trash or trash_dir())
    except KeyError as exc:
        raise _fail("unknown", kind=kind) from exc
    except OSError as exc:
        raise _fail("os", detail=exc.strerror or exc) from exc
    raise _fail("unknown", kind=kind)
