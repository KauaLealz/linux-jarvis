"""Command lists and categories for ``run`` and ``terminal`` (plan 2033-2061, 1836-1918).

Pure: parsing and classification read the file system (does the target exist?) but
never change it. ``classify`` answers three questions about a command line:

* where it runs: in the read-only box, outside it (fixed list of system queries), or
  in the write box (``changes=true``);
* its category (edit list, bigger-change list, forbidden list, everything else);
* its final form: ``rm`` never runs, it becomes ``gio trash`` with a notice.

The lexer is a small bash subset. Anything it does not understand counts as the
stricter category, never the looser one.
"""

from __future__ import annotations

import fnmatch
import glob
import os
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from linux_jarvis.policy.types import Category, strictest
from linux_jarvis.shell.sandbox import SECRET_DIRS, SECRET_FILES

# --------------------------------------------------------------------------- lexer

#: Operators that separate commands. ``|&`` is a pipe that also carries stderr.
SEPARATORS = ("&&", "||", "|&", ";;", "|", ";", "&", "\n")
#: Redirections, longest first. ``<<`` (here-documents) are not parsed: sensitive.
REDIRECTS = ("&>>", "&>", "2>>", "2>", "1>>", "1>", ">>", ">|", ">", "<<<", "<<", "<")
_WORD_END = frozenset(" \t\n;&|<>(){}")


@dataclass
class Word:
    text: str  # with quotes removed
    raw: str  # as written
    start: int = 0  # offsets in the line
    end: int = 0
    expands: bool = False  # unquoted or double-quoted $ or ` (value unknown before running)
    globs: bool = False  # unquoted * ? [


@dataclass
class Segment:
    """One simple command: words, redirections, and the operator that ends it."""

    words: list[Word] = field(default_factory=list)
    redirects: list[tuple[str, Word]] = field(default_factory=list)
    op: str = ""  # operator after it ("|", "&&", ...; "" at the end)
    start: int = 0  # offsets in the original line
    end: int = 0

    @property
    def argv(self) -> list[str]:
        return [w.text for w in self.words]

    @property
    def head(self) -> str:
        return os.path.basename(self.words[0].text) if self.words else ""


@dataclass
class Parsed:
    segments: list[Segment]
    problems: list[str]  # constructs that make the line "the rest" (sensitive)


def parse(line: str) -> Parsed:
    """Split a bash line into simple commands. Never raises."""
    segments: list[Segment] = []
    problems: list[str] = []
    seg = Segment(start=0)
    i, n = 0, len(line)
    pending: str | None = None

    def flush(op: str, at: int) -> None:
        nonlocal seg
        seg.op, seg.end = op, at
        if seg.words or seg.redirects:
            segments.append(seg)
        elif op and op != "\n":
            problems.append(f"empty command before {op!r}")
        seg = Segment(start=at + len(op))

    while i < n:
        c = line[i]
        if c in " \t":
            i += 1
            continue
        if c == "#" and (i == 0 or line[i - 1] in " \t\n;&|"):
            nl = line.find("\n", i)
            i = n if nl < 0 else nl
            continue
        if line.startswith(("<(", ">("), i):
            problems.append("process substitution")
        red = next((r for r in REDIRECTS if line.startswith(r, i)), None)
        sep = None if red and red.startswith("&") else next((s for s in SEPARATORS if line.startswith(s, i)), None)
        if sep is not None:
            if pending:
                problems.append("redirection without a target")
                pending = None
            flush(sep, i)
            i += len(sep)
            continue
        if red is not None:
            if red in ("<<", "<<<"):
                problems.append("here-document")
            i += len(red)
            if line.startswith("&", i):
                j = i + 1
                while j < n and (line[j].isdigit() or line[j] == "-"):
                    j += 1
                if j > i + 1 and (j >= n or line[j] in _WORD_END):
                    i = j  # 2>&1, >&2, >&-: a file descriptor, not a file
                    continue
                i += 1  # >&file writes stdout and stderr to the file, like &>file
            pending = red
            continue
        if c in "(){}":
            problems.append("subshell or group")
            i += 1
            continue
        word, i = _read_word(line, i, problems)
        if pending is not None:
            seg.redirects.append((pending, word))
            pending = None
        else:
            seg.words.append(word)
    if pending:
        problems.append("redirection without a target")
    flush("", n)
    return Parsed(segments, problems)


def _read_word(line: str, i: int, problems: list[str]) -> tuple[Word, int]:
    out: list[str] = []
    start, n = i, len(line)
    expands = globs = False
    while i < n and line[i] not in _WORD_END:
        c = line[i]
        if c == "\\":
            if i + 1 < n:
                out.append(line[i + 1])
            i += 2
        elif c == "'":
            end = line.find("'", i + 1)
            if end < 0:
                problems.append("unclosed quote")
                end = n
            out.append(line[i + 1 : end])
            i = end + 1
        elif c == '"':
            i += 1
            while i < n and line[i] != '"':
                if line[i] == "\\" and i + 1 < n and line[i + 1] in '"\\$`':
                    out.append(line[i + 1])
                    i += 2
                    continue
                if line[i] in "$`":
                    expands = True
                    if line[i] == "`" or line.startswith("$(", i):
                        problems.append("command substitution")
                out.append(line[i])
                i += 1
            if i >= n:
                problems.append("unclosed quote")
            i += 1
        else:
            if c in "$`":
                expands = True
                if c == "`" or line.startswith("$(", i):
                    problems.append("command substitution")
            elif c in "*?[":
                globs = True
            out.append(c)
            i += 1
    return Word("".join(out), line[start:i], start, min(i, n), expands=expands, globs=globs), i


# --------------------------------------------------------------------------- lists

#: Commands that run outside the box because they need the system (D-Bus, the
#: whole process list, the host network). Only these exact forms, as a simple
#: command or as the first stage of a pipe (the rest of the pipe stays in the box).
#: Each entry: (command, argv prefix after the command, more arguments allowed).
#: ``NEUTRAL_FLAGS`` are ignored when matching.
SYSTEM_QUERIES: tuple[tuple[str, tuple[str, ...], bool], ...] = (
    ("gsettings", ("get",), True),
    ("gsettings", ("list-keys",), True),
    ("gsettings", ("list-recursively",), True),
    ("gsettings", ("list-schemas",), True),
    ("gsettings", ("range",), True),
    ("gsettings", ("describe",), True),
    ("nmcli", (), False),
    ("nmcli", ("general", "status"), False),
    ("nmcli", ("device", "status"), False),
    ("nmcli", ("device", "show"), True),
    ("nmcli", ("device", "wifi", "list"), True),
    ("nmcli", ("connection", "show"), True),
    ("nmcli", ("radio",), False),
    ("pactl", ("list",), True),
    ("pactl", ("info",), False),
    ("pactl", ("get-default-sink",), False),
    ("pactl", ("get-default-source",), False),
    ("pactl", ("get-sink-volume",), True),
    ("pactl", ("get-sink-mute",), True),
    ("wpctl", ("status",), True),
    ("wpctl", ("get-volume",), True),
    ("wpctl", ("inspect",), True),
    ("systemctl", ("status",), True),
    ("systemctl", ("is-active",), True),
    ("systemctl", ("is-enabled",), True),
    ("systemctl", ("is-failed",), True),
    ("systemctl", ("list-units",), True),
    ("systemctl", ("list-unit-files",), True),
    ("systemctl", ("list-timers",), True),
    ("systemctl", ("show",), True),
    ("systemctl", ("--failed",), True),
    ("systemd-analyze", ("blame",), False),
    ("systemd-analyze", ("critical-chain",), True),
    ("systemd-analyze", (), False),
    ("journalctl", (), True),
    ("loginctl", ("list-sessions",), False),
    ("loginctl", ("show-session",), True),
    ("loginctl", ("session-status",), True),
    ("playerctl", ("status",), False),
    ("playerctl", ("metadata",), True),
    ("playerctl", ("-l",), False),
    ("upower", ("-e",), False),
    ("upower", ("-d",), False),
    ("upower", ("-i",), True),
    ("powerprofilesctl", ("get",), False),
    ("powerprofilesctl", ("list",), False),
    ("timedatectl", ("status",), False),
    ("timedatectl", (), False),
    ("hostnamectl", (), False),
    ("localectl", ("status",), False),
    ("resolvectl", ("status",), True),
    ("ps", (), True),
    ("top", (), True),  # batch mode with a count only (_TOP_BATCH, _TOP_ITERATIONS)
    # System load. They read /proc and print; no argument makes them run or write anything.
    ("uptime", (), True),
    ("free", (), True),
    ("vmstat", (), True),
    ("iostat", (), True),
    ("df", (), True),
    ("pgrep", (), True),
    ("pidof", (), True),
    ("ss", (), True),
    ("ip", ("addr",), False),
    ("ip", ("-br", "addr"), False),
    ("ip", ("route",), False),
    ("ip", ("link",), False),
    ("localsearch", ("search",), True),
    ("tracker3", ("search",), True),
    ("xdg-mime", ("query",), True),
    ("xdg-settings", ("get",), True),
)
#: Flags dropped before matching (they only change the output or the target bus).
NEUTRAL_FLAGS = frozenset({"--user", "--no-pager", "--full", "-l", "-a", "--all", "--plain", "-t", "--terse", "-p"})
#: journalctl flags that change the journal: never a query.
JOURNAL_WRITES = (
    "--vacuum", "--rotate", "--flush", "--relinquish", "--sync", "--setup-keys", "--update-catalog", "--cursor-file",
)  # fmt: skip
#: ps options followed by a value (``-o pid,etime``): the value is not an option.
_PS_VALUE_OPTS = frozenset("oOpquUgGCtsk")
#: Properties ``systemctl show`` may print. Environment= and the like can hold secrets.
_SYSTEMCTL_SHOW_SECRET = re.compile(r"environment|exec|credential|setenv|passenv", re.IGNORECASE)
#: top must exit by itself: batch mode (``-b``) and a count (``-n1``), alone or joined (``-bn1``).
_TOP_BATCH = re.compile(r"^-[a-zA-Z]*b")
_TOP_ITERATIONS = re.compile(r"^-[a-zA-Z]*n\d*$")

#: The simple sound commands voice runs (plan 2181, V6: volume, pause, next, lock the
#: screen), exact forms only. They are edits, so balanced mode does them; policy also lets
#: them through while the screen is locked. ``busctl`` is voice's fallback without playerctl.
_VOLUME = r"\d+(\.\d+)?%?[+-]?"
SOUND_LINES = (
    re.compile(rf"wpctl set-volume( -l \d+(\.\d+)?)? @DEFAULT_AUDIO_SINK@ {_VOLUME}"),
    re.compile(r"playerctl --all-players (pause|next)"),
    re.compile(
        r"busctl --user call org\.mpris\.MediaPlayer2\.[A-Za-z0-9_.-]+ /org/mpris/MediaPlayer2 "
        r"org\.mpris\.MediaPlayer2\.Player (Pause|Next)"
    ),
    re.compile(r"loginctl lock-session"),
)

#: Edit list (plan 2047): ordinary changes that keep an undo copy.
EDIT_COMMANDS = frozenset({"mkdir", "touch", "rmdir", "playerctl", "wpctl"})
EDIT_GIT = frozenset({"add", "commit", "init"})
#: Commands that only print their arguments: with a redirection they write a file.
PRINTERS = frozenset({"echo", "printf", "true", ":", "date"})

#: Bigger changes (plan 2050): trash, settings, installs, publishing.
SEND_CHANGE: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("gio", ("trash",)),
    ("gsettings", ("set",)),
    ("gsettings", ("reset",)),
    ("gsettings", ("reset-recursively",)),
    ("dconf", ("write",)),
    ("dconf", ("reset",)),
    ("flatpak", ("install",)),
    ("flatpak", ("uninstall",)),
    ("flatpak", ("update",)),
    ("snap", ("install",)),
    ("snap", ("remove",)),
    ("snap", ("refresh",)),
    ("git", ("push",)),
    ("systemctl", ("start",)),
    ("systemctl", ("stop",)),
    ("systemctl", ("restart",)),
    ("systemctl", ("enable",)),
    ("systemctl", ("disable",)),
    ("nmcli", ("radio",)),
    ("nmcli", ("connection", "up")),
    ("nmcli", ("connection", "down")),
    ("nmcli", ("device", "wifi", "connect")),
    ("pactl", ("set-sink-volume",)),
    ("pactl", ("set-sink-mute",)),
    ("pactl", ("set-default-sink",)),
    ("powerprofilesctl", ("set",)),
    ("xdg-settings", ("set",)),
    ("xdg-mime", ("default",)),
)

#: Forbidden (plan 2053): only the user may run these.
USER_ONLY_COMMANDS = frozenset(
    {"sudo", "su", "pkexec", "doas", "run0", "dd", "passwd", "chpasswd", "shred", "wipefs", "fdisk", "sfdisk",
     "gdisk", "parted", "mkswap", "trash-empty"}
)  # fmt: skip
DOWNLOADERS = frozenset({"curl", "wget"})
SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ksh", "fish", "python", "python3", "perl", "ruby", "node"})
#: Words that make a line "the rest" no matter the command (plan 2055).
SENSITIVE_HEADS = frozenset({"eval", "exec", "source", ".", "xargs", "env", "nohup", "setsid", "timeout", "command"})

#: Open list: starts an app or a window (category Open).
OPEN_COMMANDS: tuple[tuple[str, tuple[str, ...]], ...] = (("xdg-open", ()), ("gio", ("open",)), ("gtk-launch", ()))
#: claude flags Jarvis may pass. Anything that approves on the user's behalf is forbidden.
CLAUDE_FLAGS = frozenset({"--model", "--continue", "-c", "--resume", "-r", "--add-dir", "--permission-mode", "-n",
                          "--name"})  # fmt: skip
CLAUDE_FLAGS_WITH_VALUE = frozenset({"--model", "--resume", "-r", "--add-dir", "--permission-mode", "-n", "--name"})
CLAUDE_SAFE_MODES = frozenset({"default", "plan"})

RM_COMMANDS = frozenset({"rm", "unlink"})


# --------------------------------------------------------------------------- paths


def autorun_paths(home: Path, config_dir: Path, *read_only: Path) -> list[Path]:
    """Files that run by themselves later (plan 1912-1914), plus Jarvis's own config
    and the other ``read_only`` paths (``policy.apps.read_only_paths``: the policy state).

    Commands that write see them read-only; writing one is sensitive. Beyond the
    plan's examples: other shell start files, environment.d, desktop entries, editor and
    readline start files, D-Bus and systemd services, GNOME Shell extensions and Python's
    user packages (a ``.pth`` file there runs with every ``python``).
    """
    names = [
        ".bashrc", ".bash_profile", ".bash_login", ".bash_logout", ".bash_aliases", ".profile", ".zshrc", ".zshenv",
        ".zprofile", ".zlogin", ".xprofile", ".xsessionrc", ".xinitrc", ".xsession", ".pam_environment", ".inputrc",
        ".vimrc", ".gitconfig", ".ssh", ".config/autostart", ".config/systemd", ".config/environment.d",
        ".config/fish", ".config/git", ".config/nvim", ".local/bin", ".local/lib", ".local/share/applications",
        ".local/share/dbus-1", ".local/share/systemd", ".local/share/gnome-shell/extensions", ".claude",
        ".claude.json",
    ]  # fmt: skip
    return [home / n for n in names] + list(dict.fromkeys([config_dir, *read_only]))


def git_hooks_for(paths: Iterable[Path]) -> list[Path]:
    """``.git/hooks`` (and ``.git/config``) of the repositories holding ``paths``."""
    found: list[Path] = []
    for p in paths:
        for parent in (p, *p.parents):
            git = parent / ".git"
            if git.is_dir():
                for sub in (git / "hooks", git / "config"):
                    if sub not in found:
                        found.append(sub)
                break
    return found


def resolve_path(text: str, cwd: Path, home: Path) -> Path:
    if text == "~" or text.startswith("~/"):
        text = str(home) + text[1:]
    p = Path(text)
    if not p.is_absolute():
        p = cwd / p
    # realpath follows symlinks of the parts that exist: a link into ~/.config/autostart counts.
    return Path(os.path.realpath(os.path.normpath(p)))


def is_protected(path: Path, protected: Sequence[Path], *, whole_tree: bool = False) -> bool:
    """``path`` is a protected file, inside one, or (when moving or deleting a whole
    tree) a folder that holds one."""
    for prot in protected:
        if path == prot or prot in path.parents:
            return True
        if whole_tree and path in prot.parents:
            return True
    return False


# --------------------------------------------------------------------------- classify


@dataclass(frozen=True)
class Classified:
    command: str
    category: Category
    sandboxed: bool
    note: str = ""
    touches: tuple[str, ...] = ()
    reasons: tuple[str, ...] = ()  # why the category, for the log and tests


def _strip_neutral(args: list[str]) -> list[str]:
    return [a for a in args if a not in NEUTRAL_FLAGS]


def is_system_query(argv: Sequence[str]) -> bool:
    """A command of the fixed list that runs outside the box (plan 2033-2040)."""
    if not argv:
        return False
    head = argv[0]
    if "/" in head:
        return False  # only the commands on PATH, never ./gsettings
    args = _strip_neutral(list(argv[1:]))
    if head == "journalctl" and any(a.startswith(JOURNAL_WRITES) for a in args):
        return False
    if head == "top" and not (
        any(_TOP_BATCH.match(a) for a in argv[1:]) and any(_TOP_ITERATIONS.match(a) for a in argv[1:])
    ):
        return False
    if _shows_secrets_or_changes(head, list(argv[1:])):
        return False
    for cmd, prefix, more in SYSTEM_QUERIES:
        if cmd != head or tuple(args[: len(prefix)]) != prefix:
            continue
        if more or len(args) == len(prefix):
            return True
    return False


def _ps_shows_environment(args: list[str]) -> bool:
    """BSD ``e`` (``ps auxe``, ``ps eww``) prints every process's environment."""
    skip = False
    for a in args:
        if skip:
            skip = False
            continue
        if a.startswith("--"):
            skip = a in ("--format", "--sort", "--pid", "--ppid", "--user", "--group", "--tty", "--sid", "-C")
            continue
        if a.startswith("-"):
            skip = len(a) > 1 and a[-1] in _PS_VALUE_OPTS
            continue
        if "e" in a:
            return True  # shortcut: also refuses a BSD value like ``o etime``; it then runs in the box
        skip = a[-1:] in ("o", "O", "p", "t", "U", "k")
    return False


def _shows_secrets_or_changes(head: str, args: list[str]) -> bool:
    """Forms of the system queries that print secrets or change something: they
    stay in the box (where they see nothing) instead of running outside."""
    if head == "ps":
        return _ps_shows_environment(args)
    if head == "nmcli":
        return any(a.startswith(("-s", "--s")) for a in args)  # -s/--show-secrets prints Wi-Fi keys
    if head == "ss":
        return any(a == "--kill" or (a.startswith("-") and not a.startswith("--") and "K" in a) for a in args)
    if head == "systemctl" and "show" in args:
        props = [a.split("=", 1)[1] for a in args if a.startswith("--property=")]
        # -P X is --value --property=X.
        props += [args[i + 1] for i, a in enumerate(args[:-1]) if a in ("-p", "-P", "--property")]
        props += [a[2:] for a in args if a.startswith(("-p", "-P")) and len(a) > 2]
        return not props or any(_SYSTEMCTL_SHOW_SECRET.search(p) for p in props)
    return False


@dataclass
class Unit:
    """One pipeline of a list (``a | b && c; d``). ``query`` runs outside the box and
    pipes into ``rest`` (in the box); without a query, all of ``rest`` runs in the box."""

    query: list[str] | None
    rest: str
    op: str = ""  # operator before it: "", ";", "\n", "&&" or "||"


#: Builtins whose effect a later part of the line would see (folder, variables, exit).
#: A line with one of them runs whole in the box: its parts run in separate shells.
_STATEFUL = frozenset({
    "cd", "pushd", "popd", "export", "unset", "set", "shopt", "alias", "declare", "typeset", "local",
    "readonly", "source", ".", "eval", "exec", "trap", "umask", "read", "mapfile", "readarray", "shift",
    "hash", "enable", "ulimit", "builtin", "exit", "return",
})  # fmt: skip


def _query_unit(line: str, group: list[Segment], op: str) -> Unit:
    first = group[0]
    plain = not first.redirects and not any(w.expands or w.globs for w in first.words)
    if plain and first.op != "|&" and is_system_query(first.argv):
        rest = line[group[1].start : group[-1].end].strip() if len(group) > 1 else ""
        return Unit(first.argv, rest, op)
    return Unit(None, line[first.start : group[-1].end].strip(), op)


def system_units(line: str) -> list[Unit] | None:
    """``uptime; top -bn1 | head -15 && echo ok`` -> one ``Unit`` per pipeline, so each
    system query runs outside the box (plan 2032-2040) and sees every process, while the
    rest of the line stays in the box. None when no pipeline starts with a system query
    or the line has a shape this split cannot keep (background, groups, ``cd``...)."""
    parsed = parse(line)
    if parsed.problems or not parsed.segments:
        return None
    units: list[Unit] = []
    group: list[Segment] = []
    op = ""
    for seg in parsed.segments:
        if seg.op in ("&", ";;"):
            return None
        argv = seg.argv
        if argv and (argv[0] in _STATEFUL or re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", argv[0])):
            return None
        group.append(seg)
        if seg.op in ("|", "|&"):
            continue
        units.append(_query_unit(line, group, op))
        op, group = seg.op, []
    if group or not any(u.query for u in units):
        return None
    return units


def split_system_pipe(line: str) -> tuple[list[str], str] | None:
    """``ps aux | sort -k3 | head`` -> (["ps", "aux"], "sort -k3 | head"): the first
    stage is a system query run outside the box, the rest of the pipe stays inside.
    None when the line is not of that shape."""
    units = system_units(line)
    if units is None or len(units) != 1 or units[0].query is None:
        return None
    return units[0].query, units[0].rest


#: grep options followed by a value (``-m 5``, ``--exclude-dir .git``).
_GREP_VALUE_SHORT = frozenset("efmABCdD")
_GREP_VALUE_LONG = frozenset(
    {
        "--regexp",
        "--file",
        "--max-count",
        "--exclude-dir",
        "--include",
        "--exclude",
        "--label",
        "--context",
        "--after-context",
        "--before-context",
        "--directories",
    }
)


def grep_skips_start(line: str) -> bool:
    """A recursive grep whose ``--exclude-dir`` glob also matches its start folder
    ``.`` (``grep -r x . --exclude-dir='.*'``): GNU grep then skips the whole search
    and exits 1 as if nothing matched (acceptance task 1)."""
    for seg in parse(line).segments:
        if seg.head not in ("grep", "egrep", "fgrep", "rgrep"):
            continue
        recursive, globs, operands, pattern_given = seg.head == "rgrep", [], [], False
        args = seg.argv[1:]
        i = 0
        while i < len(args):
            a = args[i]
            i += 1
            if a.startswith("--"):
                name, eq, value = a.partition("=")
                if name in _GREP_VALUE_LONG and not eq and i < len(args):
                    value, i = args[i], i + 1
                recursive |= name in ("--recursive", "--dereference-recursive") or (
                    name == "--directories" and value == "recurse"
                )
                pattern_given |= name in ("--regexp", "--file")
                if name == "--exclude-dir":
                    globs.append(value)
            elif a.startswith("-") and len(a) > 1:
                for j, c in enumerate(a[1:], 1):
                    recursive |= c in "rR"
                    if c in _GREP_VALUE_SHORT:
                        value = a[j + 1 :] or (args[i] if i < len(args) else "")
                        i += 0 if a[j + 1 :] else 1
                        pattern_given |= c in "ef"
                        recursive |= c == "d" and value == "recurse"
                        break
            else:
                operands.append(a)
        starts = operands if pattern_given else operands[1:]
        dots = [p.rstrip("/") for p in starts or ["."] if p.rstrip("/") in (".", "..")]
        if recursive and any(fnmatch.fnmatchcase(d, g) for d in dots for g in globs):
            return True
    return False


def is_sound_command(seg: Segment) -> bool:
    """One of voice's simple sound commands (``SOUND_LINES``), with plain words only."""
    if seg.redirects or any(w.expands or w.globs or w.raw != w.text for w in seg.words):
        return False
    return any(p.fullmatch(" ".join(seg.argv)) for p in SOUND_LINES)


def _match(argv: Sequence[str], table: Iterable[tuple[str, tuple[str, ...]]]) -> bool:
    if not argv:
        return False
    head, args = os.path.basename(argv[0]), _strip_neutral(list(argv[1:]))
    return any(head == cmd and tuple(args[: len(pre)]) == pre for cmd, pre in table)


def rewrite_rm(seg: Segment) -> list[str]:
    """``rm -rf a b`` -> ``gio trash -f -- a b`` (plan 2058). Options are dropped."""
    force, paths, opts_done = False, [], False
    for w in seg.words[1:]:
        if not opts_done and w.text == "--":
            opts_done = True
        elif not opts_done and w.text.startswith("-") and w.text != "-":
            force = force or "f" in w.text.lstrip("-")[:8] or w.text == "--force"
        else:
            paths.append(w.raw)
    return ["gio", "trash", *(["-f"] if force else []), "--", *paths]


def expand(word: Word, cwd: Path, home: Path) -> list[Path]:
    if word.globs and not word.expands:
        hits = sorted(glob.glob(str(resolve_path(word.text, cwd, home))))
        return [Path(h) for h in hits] or [resolve_path(word.text, cwd, home)]
    return [resolve_path(word.text, cwd, home)]


def operands(words: Sequence[Word]) -> tuple[list[Word], set[str]]:
    opts: set[str] = set()
    operands: list[Word] = []
    done = False
    for w in words:
        if not done and w.text == "--":
            done = True
        elif not done and w.text.startswith("-") and w.text != "-":
            opts.add(w.text)
        else:
            operands.append(w)
    return operands, opts


def copy_targets(seg: Segment, cwd: Path, home: Path) -> tuple[list[Path], list[Path], bool] | None:
    """(sources, targets, overwrites) of cp/mv, or None when the shape is unknown."""
    ops, opts = operands(seg.words[1:])
    if any(o.startswith(("-t", "--target-directory", "-T", "--no-target-directory", "-S", "--suffix")) for o in opts):
        return None
    no_clobber = bool(opts & {"-n", "--no-clobber", "--update=none", "--update=none-fail"}) or any(
        o.startswith("-") and not o.startswith("--") and "n" in o for o in opts
    )
    if len(ops) < 2 or any(w.expands for w in ops):
        return None
    dest = resolve_path(ops[-1].text, cwd, home)
    last = [w.text.rstrip("/").rsplit("/", 1)[-1] for w in ops[:-1]]
    if ".." in last:
        return None
    sources = [p for w in ops[:-1] for p in expand(w, cwd, home)]
    if "." in last:
        # ``cp -r x/. ~/``: the contents of x land in dest itself.
        if len(ops) != 2:
            return None
        targets = [dest]
    elif dest.is_dir() or ops[-1].text.endswith("/"):
        targets = [dest / s.name for s in sources]
    elif len(sources) == 1:
        targets = [dest]
    else:
        return None
    overwrites = not no_clobber and any(t.exists() or t.is_symlink() for t in targets)
    return sources, targets, overwrites


def _claude_category(seg: Segment, cwd: Path, home: Path) -> tuple[Category, str]:
    """Claude Code reads the files of its folders without asking: a launch whose folder
    (cwd or ``--add-dir``) is a secret folder is the user's call, and one whose folder
    holds secret folders (the home folder, ``/``) asks."""
    args = seg.argv[1:]
    if any(w.expands or w.globs for w in seg.words[1:]):
        return Category.SENSITIVE, "claude with a computed argument"
    secrets = [Path(os.path.realpath(home / d)) for d in (*SECRET_DIRS, *SECRET_FILES)]
    folders = [resolve_path(str(cwd), cwd, home)]
    i = 0
    while i < len(args):
        a = args[i]
        if a in ("--dangerously-skip-permissions", "--allow-dangerously-skip-permissions") or a.startswith(
            ("--allowedTools", "--allowed-tools")
        ):
            return Category.USER_ONLY, "approving Claude Code's permissions is the user's call"
        if a.startswith("-") and a.split("=", 1)[0] not in CLAUDE_FLAGS:
            return Category.SENSITIVE, f"unknown claude option {a}"
        if a.split("=", 1)[0] == "--permission-mode":
            mode = a.split("=", 1)[1] if "=" in a else (args[i + 1] if i + 1 < len(args) else "")
            if mode not in CLAUDE_SAFE_MODES:
                return Category.USER_ONLY, f"permission mode {mode or '?'} approves on the user's behalf"
        if a.split("=", 1)[0] == "--add-dir":
            # --add-dir takes several folders: every word up to the next option.
            if "=" in a:
                folders.append(resolve_path(a.split("=", 1)[1] or ".", cwd, home))
            while i + 1 < len(args) and not args[i + 1].startswith("-"):
                i += 1
                folders.append(resolve_path(args[i], cwd, home))
        elif a in CLAUDE_FLAGS_WITH_VALUE:
            i += 1
        i += 1
    for folder in folders:
        if is_protected(folder, secrets):
            return Category.USER_ONLY, f"Claude Code in a secret folder: {folder}"
    for folder in folders:
        if is_protected(folder, secrets, whole_tree=True):
            return Category.SENSITIVE, f"Claude Code could read the secret folders under {folder}"
    return Category.OPEN, "start Claude Code"


def _deletes_for_good(argv: Sequence[str]) -> bool:
    """``git clean -f``, ``truncate``, ``rsync --delete``: deleting for good (plan 673, 1867)."""
    head, args = os.path.basename(argv[0]) if argv else "", list(argv[1:])
    if head == "truncate":
        return True
    if head == "git" and "clean" in args:
        after = args[args.index("clean") + 1 :]
        return any(a == "--force" or (a.startswith("-") and not a.startswith("--") and "f" in a) for a in after)
    if head == "rsync":
        return any(a.startswith("--del") for a in args)
    return False


def _pipe_to_shell(parsed: Parsed) -> bool:
    """``curl ... | sh`` (plan 2053)."""
    seen_download = False
    for seg in parsed.segments:
        if seg.head in DOWNLOADERS:
            seen_download = True
        elif seen_download and seg.head in SHELLS:
            return True
        if seg.op not in ("|", "|&"):
            seen_download = False
    return False


def classify(
    command: str, *, changes: bool, cwd: Path, home: Path, config_dir: Path, read_only: Sequence[Path] = ()
) -> Classified:
    """Category, place and final form of one command line. ``read_only``: more paths
    kept read-only like ``config_dir`` (see ``autorun_paths``)."""
    command = command.strip()
    parsed = parse(command)
    if not changes:
        split = split_system_pipe(command)
        if split is not None and not split[1]:
            return Classified(command, Category.READ, sandboxed=False, reasons=("system query",))
        return Classified(command, Category.READ, sandboxed=True, reasons=("read-only box",))

    protected = autorun_paths(home, config_dir, *read_only)
    reasons: list[str] = []
    cats: list[Category] = []
    touches: list[Path] = []
    notes: list[str] = []
    pieces: list[str] = []  # rebuilt line when rm is rewritten
    cursor = 0

    def mark(cat: Category, why: str) -> None:
        cats.append(cat)
        reasons.append(why)

    if parsed.problems:
        mark(Category.SENSITIVE, ", ".join(sorted(set(parsed.problems))))
    if _pipe_to_shell(parsed):
        mark(Category.USER_ONLY, "a download piped into a shell")

    for seg in parsed.segments:
        argv = seg.argv
        head = seg.head
        writes: list[Path] = []
        trees: list[Path] = []
        if seg.op == "&":
            mark(Category.SENSITIVE, "runs in the background")
        if argv and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", argv[0]):
            mark(Category.SENSITIVE, "sets variables for the command")
        for red, target in seg.redirects:
            if red.startswith("<"):
                continue
            if target.text in ("/dev/null", "/dev/stdout", "/dev/stderr"):
                continue
            if target.expands:
                mark(Category.SENSITIVE, "writes to a computed path")
                continue
            writes.append(resolve_path(target.text, cwd, home))

        if not argv:
            mark(Category.EDIT if writes else Category.SENSITIVE, "redirection only")
        elif head in USER_ONLY_COMMANDS or head.startswith("mkfs"):
            mark(Category.USER_ONLY, f"{head} is on the forbidden list")
        elif (head == "gio" and (argv[1:2] == ["remove"] or "--empty" in argv)) or _deletes_for_good(argv):
            mark(Category.USER_ONLY, "deleting for good is the user's call")
        elif head == "find" and any(a in ("-delete", "-exec", "-execdir", "-ok", "-okdir") for a in argv):
            if any(a in RM_COMMANDS or a == "-delete" for a in argv):
                mark(Category.USER_ONLY, "deleting for good is the user's call")
            else:
                mark(Category.SENSITIVE, "find runs another command")
        elif head in SENSITIVE_HEADS:
            if any(a in RM_COMMANDS for a in argv[1:]):
                mark(Category.USER_ONLY, "rm through another command cannot go to the trash")
            else:
                mark(Category.SENSITIVE, f"{head} runs another command")
        elif head in SHELLS and any(a.startswith("-") and not a.startswith("--") and "c" in a for a in argv[1:]):
            mark(Category.SENSITIVE, f"{head} -c")
        elif head in RM_COMMANDS:
            pieces.append(command[cursor : seg.words[0].start])
            pieces.append(" ".join(rewrite_rm(seg)))
            cursor = seg.words[-1].end
            notes.append("rm replaced by gio trash")
            ops, _ = operands(seg.words[1:])
            for w in ops:
                trees.extend(expand(w, cwd, home))
            if any(w.expands for w in ops):
                mark(Category.SENSITIVE, f"{head} on a computed path")
            else:
                mark(Category.SEND_CHANGE, "rm -> gio trash")
        elif head == "gio" and argv[1:2] == ["trash"]:
            ops, opts = operands(seg.words[2:])
            if "--restore" in opts or "--list" in opts:
                mark(Category.EDIT, "trash restore or list")
            else:
                for w in ops:
                    trees.extend(expand(w, cwd, home))
                if any(w.expands for w in ops):
                    mark(Category.SENSITIVE, "gio trash on a computed path")
                else:
                    mark(Category.SEND_CHANGE, "gio trash")
        elif head in ("cp", "mv"):
            shape = copy_targets(seg, cwd, home)
            if shape is None:
                mark(Category.SENSITIVE, f"{head} with a shape the lists do not know")
            else:
                sources, targets, overwrites = shape
                writes.extend(targets)
                if head == "mv":
                    trees.extend(sources)
                if any(src.is_dir() for src in sources):
                    # A folder lands whole: it must not hold or replace a file that runs by itself.
                    trees.extend(targets)
                if overwrites:
                    mark(Category.SENSITIVE, f"{head} overwrites an existing file")
                else:
                    mark(Category.EDIT, f"{head} without overwriting")
        elif head in ("mkdir", "touch", "rmdir"):
            ops, _ = operands(seg.words[1:])
            for w in ops:
                writes.extend(expand(w, cwd, home))
            if any(w.expands for w in ops):
                mark(Category.SENSITIVE, f"{head} on a computed path")
            else:
                mark(Category.EDIT, f"{head}")
        elif head == "git" and argv[1:2] == ["init"] and any(a.startswith("--template") for a in argv[2:]):
            mark(Category.SENSITIVE, "git init --template copies hooks that run by themselves")
        elif head == "git" and len(argv) > 1 and argv[1] in EDIT_GIT:
            mark(Category.EDIT, f"git {argv[1]}")
        elif is_sound_command(seg):
            mark(Category.EDIT, "simple sound command")
        elif head in EDIT_COMMANDS:
            mark(Category.EDIT, head)
        elif head == "claude":
            cat, why = _claude_category(seg, cwd, home)
            mark(cat, why)
        elif _match(argv, OPEN_COMMANDS):
            mark(Category.OPEN, head)
        elif _match(argv, SEND_CHANGE):
            mark(Category.SEND_CHANGE, " ".join(argv[:2]))
        elif is_system_query(argv) and not seg.redirects:
            mark(Category.READ, "system query")
        elif head in PRINTERS and writes:
            mark(Category.EDIT, f"{head} into a file")
        elif head == "tee":
            ops, _ = operands(seg.words[1:])
            writes.extend(resolve_path(w.text, cwd, home) for w in ops)
            mark(Category.EDIT if not any(w.expands for w in ops) else Category.SENSITIVE, "tee into a file")
        else:
            mark(Category.SENSITIVE, f"{head or 'the command'} is not on the lists")

        if writes and not any(c == Category.SENSITIVE for c in cats[-1:]):
            # Writing is at least an edit, whatever printed it.
            cats.append(Category.EDIT)
        touched = writes + trees
        hooks = git_hooks_for(touched)
        for p in writes:
            if is_protected(p, [*protected, *hooks]):
                mark(Category.SENSITIVE, f"changes a file that runs by itself: {p}")
        for p in trees:
            if is_protected(p, [*protected, *hooks], whole_tree=True):
                mark(Category.SENSITIVE, f"changes a file that runs by itself: {p}")
        touches.extend(touched)

    final = command
    if pieces:
        pieces.append(command[cursor:])
        final = "".join(pieces).strip()
    category = strictest(*cats) if cats else Category.SENSITIVE
    seen: list[str] = []
    for p in touches:
        if str(p) not in seen:
            seen.append(str(p))
    return Classified(
        final,
        category,
        sandboxed=False,
        note="; ".join(dict.fromkeys(notes)),
        touches=tuple(seen),
        reasons=tuple(reasons),
    )
