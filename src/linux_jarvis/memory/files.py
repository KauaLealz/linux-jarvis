"""Memory files: the source of truth, plain text the user can open and fix (plan 2309-2321).

    memory/profile.md        who you are (at most 1500 characters)
    memory/facts.md          people, places, projects, decisions
    memory/corrections.md    "always do it like this" (rules are marked kind:rule)
    memory/apps/<app>.md     how one app or site works
    memory/recipes/<n>.toml  routines (recipes.py)
    memory/journal/<day>.md  what was done each day

One item per line. The comment at the end carries the date, origin and keywords::

    - Ana is the designer of the site project. <!-- id:f-3a9c1e | created:2026-12-28 14:03 |
      updated:2026-12-28 14:03 | from:voice | about:Ana | kw:ana, designer, site, project, projeto -->

(shown on two lines here; in the file it is one line).

A line the user writes by hand without the comment is an item too: its id comes from
a hash of the file and the text, its date from the file, its origin is "file".
Writes are atomic (temp file + rename) under an advisory lock shared with the
``jarvis memory`` screen, which runs in another process.
Owner: memory (K07).
"""

from __future__ import annotations

import contextlib
import fcntl
import functools
import hashlib
import os
import re
import secrets
import time
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path

from linux_jarvis.i18n import t

PROFILE_LIMIT = 1500

KIND_FILES = {"profile": "profile.md", "fact": "facts.md", "correction": "corrections.md", "rule": "corrections.md"}
_HEADERS = {
    "profile.md": "memory.header.profile",
    "facts.md": "memory.header.facts",
    "corrections.md": "memory.header.corrections",
}
_ID_PREFIX = {"profile": "p", "fact": "f", "correction": "c", "rule": "r", "app": "a", "journal": "j"}
_ITEM = re.compile(r"^\s*[-*]\s+(?P<body>.*?)\s*(?:<!--(?P<meta>.*?)-->)?\s*$")
_DATE_FMT = "%Y-%m-%d %H:%M"


@dataclass(frozen=True)
class Entry:
    """One memory item as written in a file."""

    id: str
    kind: str
    body: str
    path: str  # relative to the memory directory ("facts.md", "apps/firefox.md")
    about: str | None = None
    created: float = 0.0
    updated: float = 0.0
    source: str = "file"
    keywords: tuple[str, ...] = ()
    hand_written: bool = False  # no metadata comment: the user wrote the line

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "kind": self.kind,
            "body": self.body,
            "path": self.path,
            "about": self.about,
            "created": self.created,
            "updated": self.updated,
            "source": self.source,
            "keywords": list(self.keywords),
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> Entry:
        kw = data.get("keywords") or []
        return cls(
            id=str(data["id"]),
            kind=str(data["kind"]),
            body=str(data["body"]),
            path=str(data["path"]),
            about=str(data["about"]) if data.get("about") else None,
            created=float(data.get("created") or 0.0),  # type: ignore[arg-type]
            updated=float(data.get("updated") or 0.0),  # type: ignore[arg-type]
            source=str(data.get("source") or "file"),
            keywords=tuple(str(k) for k in kw) if isinstance(kw, list) else (),
        )


@dataclass
class ParsedFile:
    lines: list[str] = field(default_factory=list)
    entries: list[tuple[int, Entry]] = field(default_factory=list)  # (line index, entry)


def clean_text(text: str) -> str:
    """One line, no list marker, no comment markers (they would break the format)."""
    text = re.sub(r"\s+", " ", text.replace("<!--", "").replace("-->", "")).strip()
    return re.sub(r"^[-*]\s+", "", text)


def _clean_meta(value: str) -> str:
    return re.sub(r"\s+", " ", value.replace("|", "/").replace("-->", "").replace("<!--", "")).strip()


def slug(name: str) -> str:
    """File-safe name for an app or site ("mail.google.com", "org.gnome.Nautilus")."""
    s = re.sub(r"[^A-Za-z0-9._-]+", "-", name.strip()).strip("-.").lower()
    return s[:80] or "app"


def new_id(kind: str) -> str:
    return f"{_ID_PREFIX.get(kind, 'm')}-{secrets.token_hex(3)}"


def _fmt_date(ts: float) -> str:
    return time.strftime(_DATE_FMT, time.localtime(ts))


def _parse_date(text: str, default: float) -> float:
    found = _date(text.strip())
    return default if found is None else found


@functools.lru_cache(maxsize=8192)
def _date(text: str) -> float | None:
    try:
        return time.mktime(time.strptime(text, _DATE_FMT))
    except ValueError:
        return None


def format_entry(e: Entry, default_kind: str) -> str:
    meta = [f"id:{e.id}", f"created:{_fmt_date(e.created)}", f"updated:{_fmt_date(e.updated)}", f"from:{e.source}"]
    if e.kind != default_kind:
        meta.append(f"kind:{e.kind}")
    if e.about:
        meta.append(f"about:{_clean_meta(e.about)}")
    if e.keywords:
        meta.append("kw:" + ", ".join(_clean_meta(k).replace(",", " ") for k in e.keywords))
    return f"- {clean_text(e.body)} <!-- {' | '.join(meta)} -->"


def default_kind(rel: str) -> str:
    if rel.startswith("apps/"):
        return "app"
    if rel.startswith("journal/"):
        return "journal"
    return {"profile.md": "profile", "facts.md": "fact", "corrections.md": "correction"}.get(rel, "fact")


def default_about(rel: str) -> str | None:
    return Path(rel).stem if rel.startswith("apps/") else None


class MemoryFiles:
    """Reads and writes the memory directory."""

    def __init__(self, root: Path) -> None:
        self.root = root
        #: (mtime_ns, size) of each file right after this process wrote it, so the
        #: watcher skips its own writes (``own_write``).
        self._written: dict[str, tuple[int, int]] = {}

    # ------------------------------------------------------------------ layout

    def ensure(self) -> None:
        for d in (self.root, self.root / "apps", self.root / "recipes", self.root / "journal"):
            d.mkdir(mode=0o700, parents=True, exist_ok=True)

    def rel_for(self, kind: str, about: str | None, when: float | None = None) -> str:
        if kind == "app":
            return f"apps/{slug(about or 'app')}.md"
        if kind == "journal":
            return f"journal/{time.strftime('%Y-%m-%d', time.localtime(when or time.time()))}.md"
        return KIND_FILES[kind]

    def item_files(self) -> list[str]:
        """Every file that holds items, relative to the root."""
        out = [name for name in ("profile.md", "facts.md", "corrections.md") if (self.root / name).is_file()]
        for sub in ("apps", "journal"):
            d = self.root / sub
            if d.is_dir():
                out += [f"{sub}/{p.name}" for p in sorted(d.glob("*.md")) if not p.name.startswith(".")]
        return out

    def is_item_file(self, path: Path) -> bool:
        try:
            rel = path.resolve().relative_to(self.root.resolve()).as_posix()
        except ValueError:
            return False
        if Path(rel).name.startswith("."):
            return False
        return rel in ("profile.md", "facts.md", "corrections.md") or bool(
            re.fullmatch(r"(apps|journal)/[^/]+\.md", rel)
        )

    def rel(self, path: Path) -> str:
        return path.resolve().relative_to(self.root.resolve()).as_posix()

    # ------------------------------------------------------------------ reading

    def parse(self, rel: str) -> ParsedFile:
        path = self.root / rel
        try:
            text = path.read_text(encoding="utf-8")
            mtime = path.stat().st_mtime
        except FileNotFoundError:
            return ParsedFile()
        except UnicodeDecodeError:
            text = path.read_bytes().decode("utf-8", errors="replace")
            mtime = path.stat().st_mtime
        parsed = ParsedFile(lines=text.splitlines())
        kind0, about0 = default_kind(rel), default_about(rel)
        seen: set[str] = set()
        for i, line in enumerate(parsed.lines):
            m = _ITEM.match(line)
            if not m or not m.group("body").strip():
                continue
            body = clean_text(m.group("body"))
            meta = _parse_meta(m.group("meta") or "")
            hand = "id" not in meta
            item_id = meta.get("id", "")
            if not item_id or item_id in seen:
                item_id = "h-" + hashlib.sha1(f"{rel}\n{body}".encode()).hexdigest()[:8]  # noqa: S324 - an id, not security
            if item_id in seen:
                continue
            seen.add(item_id)
            kw = tuple(k.strip() for k in meta.get("kw", "").split(",") if k.strip())
            entry = Entry(
                id=item_id,
                kind=meta.get("kind", kind0),
                body=body,
                path=rel,
                about=meta.get("about") or about0,
                created=_parse_date(meta.get("created", ""), mtime),
                updated=_parse_date(meta.get("updated", ""), mtime),
                source=meta.get("from", "file"),
                keywords=kw,
                hand_written=hand,
            )
            parsed.entries.append((i, entry))
        return parsed

    def entries(self, rel: str) -> list[Entry]:
        return [e for _, e in self.parse(rel).entries]

    def all_entries(self) -> dict[str, list[Entry]]:
        return {rel: self.entries(rel) for rel in self.item_files()}

    # ------------------------------------------------------------------ writing

    @contextlib.contextmanager
    def locked(self) -> Iterator[None]:
        self.ensure()
        fd = os.open(self.root / ".lock", os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    def _header(self, rel: str) -> list[str]:
        if rel in _HEADERS:
            return t(_HEADERS[rel]).splitlines()
        if rel.startswith("apps/"):
            return t("memory.header.app", app=Path(rel).stem).splitlines()
        if rel.startswith("journal/"):
            return t("memory.header.journal", day=Path(rel).stem).splitlines()
        return []

    def write_lines(self, rel: str, lines: list[str]) -> None:
        path = self.root / rel
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines).rstrip("\n") + "\n")
        os.replace(tmp, path)
        st = path.stat()
        self._written[rel] = (st.st_mtime_ns, st.st_size)

    def own_write(self, rel: str) -> bool:
        """True when the file is exactly as this process last wrote it."""
        try:
            st = (self.root / rel).stat()
        except FileNotFoundError:
            return False
        return self._written.get(rel) == (st.st_mtime_ns, st.st_size)

    def ensure_file(self, rel: str) -> bool:
        """Create the file with its header if missing. True when created."""
        path = self.root / rel
        if path.exists():
            return False
        with self.locked():
            if path.exists():
                return False
            self.write_lines(rel, self._header(rel))
        return True

    def put(self, entry: Entry, *, old_path: str | None = None) -> Entry:
        """Write ``entry`` (replacing the line with the same id, else appending)."""
        with self.locked():
            if old_path and old_path != entry.path:
                self._drop(old_path, entry.id)
            lines, at = self._find(entry.path, entry.id)
            lines = lines or self._header(entry.path)
            line = format_entry(entry, default_kind(entry.path))
            if at is None:
                lines.append(line)
            else:
                lines[at] = line
            self.write_lines(entry.path, lines)
        return replace(entry, hand_written=False)

    def _find(self, rel: str, item_id: str) -> tuple[list[str], int | None]:
        """The file's lines and the index of the item's line (None when absent).

        Items written by us carry ``id:<id> |`` in their comment: a plain text scan finds
        them without parsing the whole file (a 50k-item file parses in seconds). Lines
        written by hand have hashed ids: those need the full parse."""
        if item_id.startswith("h-"):
            parsed = self.parse(rel)
            return parsed.lines, next((i for i, e in parsed.entries if e.id == item_id), None)
        try:
            lines = (self.root / rel).read_text(encoding="utf-8", errors="replace").splitlines()
        except FileNotFoundError:
            return [], None
        needle = f"<!-- id:{item_id} |"
        for i, line in enumerate(lines):
            if needle in line and _ITEM.match(line):
                return lines, i
        return lines, None

    def remove(self, rel: str, item_id: str) -> bool:
        with self.locked():
            return self._drop(rel, item_id)

    def _drop(self, rel: str, item_id: str) -> bool:
        lines, at = self._find(rel, item_id)
        if at is None:
            return False
        del lines[at]
        self.write_lines(rel, lines)
        return True

    def scrub(self, needle: str, replacement: str, *, prefix: str = "") -> list[str]:
        """Replace ``needle`` in the item files under ``prefix`` (copies of a forgotten
        item, e.g. "journal/"). Returns files changed."""
        changed: list[str] = []
        with self.locked():
            for rel in self.item_files():
                if not rel.startswith(prefix):
                    continue
                path = self.root / rel
                text = path.read_text(encoding="utf-8", errors="replace")
                if needle in text:
                    self.write_lines(rel, text.replace(needle, replacement).splitlines())
                    changed.append(rel)
        return changed


def _parse_meta(meta: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for part in meta.split("|"):
        key, sep, value = part.partition(":")
        if sep and key.strip():
            out[key.strip().lower()] = value.strip()
    return out
