"""Seed app notes shipped by other modules (request from integrations-browser-vault, C).

``integrations/browser/notes/*.md`` hold notes for sites (Gmail, Calendar) with a front
matter (about, site, source, keywords, optional ``when``). On start, each one becomes
``memory/apps/<site>.md`` when that file does not exist yet, so the user's own notes
always win. Notes with ``when:`` (e.g. Gmail shortcuts, only when they are on) are
skipped until someone can tell the condition holds.
Read as files: memory never imports the browser package.
Owner: memory (K25).
"""

from __future__ import annotations

import logging
import time
from pathlib import Path

import linux_jarvis
from linux_jarvis.memory.files import Entry, MemoryFiles, clean_text, format_entry, new_id, slug

log = logging.getLogger(__name__)

SEED_DIRS = (Path(linux_jarvis.__file__).parent / "integrations" / "browser" / "notes",)


def _front_matter(text: str) -> tuple[dict[str, str], list[str]]:
    lines = text.splitlines()
    meta: dict[str, str] = {}
    if lines and lines[0].strip() == "---":
        for i, line in enumerate(lines[1:], start=1):
            if line.strip() == "---":
                return meta, lines[i + 1 :]
            key, sep, value = line.partition(":")
            if sep:
                meta[key.strip().lower()] = value.strip()
    return meta, lines


def import_seeds(files: MemoryFiles, dirs: tuple[Path, ...] = SEED_DIRS, now: float | None = None) -> list[str]:
    """Create missing app notes from the seed files. Returns the files created."""
    now = now or time.time()
    created: list[str] = []
    for d in dirs:
        if not d.is_dir():
            continue
        for path in sorted(d.glob("*.md")):
            meta, body = _front_matter(path.read_text(encoding="utf-8"))
            site = meta.get("site")
            if not site or meta.get("when"):
                continue
            rel = f"apps/{slug(site)}.md"
            if (files.root / rel).exists():
                continue
            kw = tuple(k.strip() for k in meta.get("keywords", "").split(",") if k.strip())
            lines = [line for line in body if not line.lstrip().startswith("- ")]
            for line in body:
                if line.lstrip().startswith("- ") and clean_text(line):
                    e = Entry(new_id("app"), "app", clean_text(line), rel, site, now, now, "seed", kw)
                    lines.append(format_entry(e, "app"))
            with files.locked():
                if not (files.root / rel).exists():
                    files.write_lines(rel, lines)
                    created.append(rel)
    if created:
        log.info("seed app notes added: %s", ", ".join(created))
    return created
