"""App id from a process's systemd unit, so capture, desktop and policy name an app the
same way (docs/dev/requests/capture.md, "To desktop" 3). Pure Python, no gi.

The id is the ``.desktop`` file id without ``.desktop`` ("org.gnome.Calculator").

A generic name (an interpreter such as "python3.14", "node", "bash", or GTK's "Unnamed")
is never an app id: a permission for it would cover every program behind that name
(acceptance task 30). ``interpreted_app`` names such an app by its script instead.
"""

from __future__ import annotations

import re

from linux_jarvis import brand

#: snap apps run in ``snap.<snap>.<app>-<uuid>.scope`` or ``snap.<snap>.<app>.service``;
#: their desktop file is ``<snap>_<app>.desktop`` (snap Firefox: ``firefox_firefox``).
_SNAP = re.compile(
    r"^snap\.(?P<snap>[^./]+)\.(?P<app>[^./]+?)"
    r"(?:[-.][0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})?$"
)


#: Runtimes that run someone else's program: their name says nothing about the app.
_INTERPRETER = re.compile(
    r"^(?:python|pypy|ruby|perl|php|lua|luajit|node|nodejs|deno|bun|java|gjs|electron|wine|"
    r"sh|bash|dash|zsh|fish|ksh|env)[0-9._-]*$",
    re.I,
)
#: A GApplication id ("br.dev.jarvis.Prova30"): two or more dotted elements.
_APP_ID = re.compile(r"^[A-Za-z_][\w-]*(?:\.[A-Za-z_][\w-]*)+$")
#: Options of an interpreter whose next word is their value, not the script.
_TAKES_VALUE = frozenset({"-W", "-X", "-cp", "-classpath", "--class-path", "-r", "--require", "--import"})
_SCRIPT_SUFFIXES = (".py", ".pyw", ".js", ".mjs", ".cjs", ".ts", ".jar", ".rb", ".pl", ".php", ".lua", ".sh")


#: What a toolkit calls an app that never named itself (GTK: "Unnamed").
_PLACEHOLDERS = frozenset({"unnamed", "unknown"})


def is_generic(name: str) -> bool:
    """``python3.14``, ``/usr/bin/node``, ``python3.14.desktop``, ``Unnamed``: a runtime or
    a placeholder, not an app."""
    base = name.strip().rsplit("/", 1)[-1].removesuffix(".desktop")
    return bool(base) and (_INTERPRETER.match(base) is not None or base.lower() in _PLACEHOLDERS)


def looks_like_app_id(text: str) -> bool:
    """A reverse-DNS application id (what GTK 4 gives the accessibility tree)."""
    return _APP_ID.match(text) is not None and not is_generic(text)


def interpreted_app(argv: list[str]) -> str | None:
    """The app an interpreter runs, from its command line: the script's name without its
    suffix (``python3 /x/image_app.py`` -> ``image_app``), the module of ``-m``, the jar
    of ``-jar``. None when ``argv[0]`` is not an interpreter or no program is named
    (``python3 -c ...``, a bare shell)."""
    args = [a for a in argv if a]
    while args and is_generic(args[0]):
        runtime, args = args[0], args[1:]
        if runtime.rsplit("/", 1)[-1] == "env":  # env [-opts] [VAR=val...] python3 app.py
            while args and (args[0].startswith("-") or "=" in args[0]):
                args = args[1:]
            continue
        skip = False
        for i, arg in enumerate(args):
            if skip:
                skip = False
                continue
            if arg in ("-m", "-jar") and i + 1 < len(args):
                return _program(args[i + 1])
            if arg in ("-c", "-e", "--eval", "-p", "--print"):
                return None  # inline code: no program to name
            if arg in _TAKES_VALUE:
                skip = True
                continue
            if arg.startswith("-"):
                continue
            return _program(arg)
        return None
    return None


def _program(arg: str) -> str | None:
    base = arg.rstrip("/").rsplit("/", 1)[-1]
    for suffix in _SCRIPT_SUFFIXES:
        if base.lower().endswith(suffix):
            base = base[: -len(suffix)]
            break
    return base if base and not is_generic(base) else None


def _unescape(text: str) -> str:
    return re.sub(r"\\x([0-9a-fA-F]{2})", lambda m: chr(int(m.group(1), 16)), text)


def app_id_from_unit(cgroup_path: str) -> str | None:
    """App id from the last part of a cgroup path (a systemd unit name):

    * ``app-<launcher>-<id>-<n>.scope`` (``app-gnome-org.gnome.Calculator-1234.scope``)
    * ``app-<id>@<n>.service`` (``app-org.gnome.Nautilus@1.service``)
    * ours, ``jarvis-app-<id>-<hex>.scope``
    * snap, ``snap.<snap>.<app>[-<uuid>].scope|service`` -> ``<snap>_<app>``

    None for anything else (a session service, a plain shell).
    """
    name = cgroup_path.strip().rstrip("/").rsplit("/", 1)[-1]
    for suffix in (".scope", ".service"):
        if name.endswith(suffix):
            name = name[: -len(suffix)]
            break
    else:
        return None
    if name.startswith(brand.APP_UNIT_PREFIX):
        rest = name[len(brand.APP_UNIT_PREFIX) :].rsplit("-", 1)[0]
    elif name.startswith("app-"):
        rest = name[4:]
        if "@" in rest:
            rest = rest.split("@", 1)[0]
        else:
            parts = rest.split("-")
            if len(parts) < 3:
                return None
            rest = "-".join(parts[1:-1])  # drop the launcher and the random suffix
    elif m := _SNAP.match(name):
        return f"{m.group('snap')}_{m.group('app')}"
    else:
        return None
    rest = _unescape(rest)
    return rest or None
