"""Check that the product name lives in one place: src/linux_jarvis/brand.py.

The name "Jarvis" may have to change before the public launch (trademark note in the
plan, "Lançamento público"). Code takes it from ``brand`` (``brand.NAME``, ``brand.SLUG``,
``{name}`` / ``{slug}`` in translated strings), so a rename is one file plus the few spots
this script lists.

    uv run python scripts/check_brand.py          # fails when a file gains a hard-coded name
    uv run python scripts/check_brand.py --list   # every spot left, for a rename

What it checks:

1. String literals in ``src/linux_jarvis`` (docstrings and comments are fine) that contain
   ``Jarvis``, ``jarvis`` or ``JARVIS_`` outside ``brand.py``. ``KNOWN`` holds the spots that
   existed when this check was added; a file may lose them, never gain new ones.
2. The installer's copy of the names (``packaging/install.sh``) matches ``brand.py``.
3. The systemd unit file is named after ``brand.SERVICE_UNIT``.

Renaming is described in CONTRIBUTING.md, section "Renaming the product".
"""

from __future__ import annotations

import ast
import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = ROOT / "src" / "linux_jarvis"
NAME = re.compile(r"\b(?:Jarvis|jarvis|JARVIS_)")

# shortcut: a per-file count, not a per-line list, so edits that move lines do not break
# the check. Lower a number when you replace a spot with brand; delete the entry at zero.
KNOWN: dict[str, int] = {
    "audio/ducking.py": 2,
    "audio/mic.py": 3,
    "audio/models.py": 1,
    "audio/service.py": 2,
    "audio/tts.py": 1,
    "audio/wake.py": 1,
    "daemon.py": 1,
    "desktop/portal.py": 1,
    "desktop/windows.py": 1,
    "i18n.py": 2,
    "integrations/mcp/backend.py": 1,
    "memory/learn.py": 3,
    "policy/apps.py": 1,
    "policy/engine.py": 1,
    "prompts/__init__.py": 1,  # the word the verbatim prompts use; load() swaps in brand.NAME
    "setup/doctor.py": 2,
    "shell/terminal.py": 2,
    "tools/act.py": 1,
    "tools/runtime.py": 3,
}


def brand_values() -> dict[str, str]:
    """Read brand.py without importing the package (the check runs before ``uv sync``)."""
    tree = ast.parse((PACKAGE / "brand.py").read_text(encoding="utf-8"))
    values: dict[str, str] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant):
            for target in node.targets:
                if isinstance(target, ast.Name) and isinstance(node.value.value, str):
                    values[target.id] = node.value.value
    return values


def literal_hits(path: Path) -> list[tuple[int, str]]:
    """Lines and texts of string literals (not docstrings) that hold the name."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    docstrings: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            first = node.body[0] if node.body else None
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                docstrings.add(id(first.value))
    return [
        (node.lineno, node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and id(node) not in docstrings
        and NAME.search(node.value)
    ]


def main(argv: list[str]) -> int:
    show_all = "--list" in argv
    problems: list[str] = []
    counts: Counter[str] = Counter()
    for path in sorted(PACKAGE.rglob("*.py")):
        rel = path.relative_to(PACKAGE).as_posix()
        if rel == "brand.py":
            continue
        for line, text in literal_hits(path):
            counts[rel] += 1
            if show_all:
                print(f"src/linux_jarvis/{rel}:{line}: {text[:100]!r}")

    for rel, n in sorted(counts.items()):
        allowed = KNOWN.get(rel, 0)
        if n > allowed:
            problems.append(
                f"src/linux_jarvis/{rel}: {n} string(s) hard-code the name (allowed {allowed}). "
                "Use brand.NAME / brand.SLUG, or {name} / {slug} in i18n strings."
            )
    lowered = {rel: n for rel, n in KNOWN.items() if counts.get(rel, 0) < n}

    brand = brand_values()
    script = (ROOT / "packaging" / "install.sh").read_text(encoding="utf-8")
    for var, key in (("SLUG", "SLUG"), ("NAME", "NAME"), ("DIST", "DIST")):
        match = re.search(rf"^{var}=(\S+)$", script, re.MULTILINE)
        if not match or match.group(1) != brand.get(key):
            found = match.group(1) if match else "missing"
            problems.append(f"packaging/install.sh: {var}={found}, brand.py has {key}={brand.get(key)!r}")
    unit = ROOT / "packaging" / f"{brand.get('SLUG', '')}.service"
    if not unit.exists():
        problems.append(f"packaging/: no {unit.name}; rename the unit file to brand.SERVICE_UNIT")

    for problem in problems:
        print(f"✗ {problem}")
    for rel, n in sorted(lowered.items()):
        print(f"  note: {rel} has {counts.get(rel, 0)} spot(s) now, KNOWN says {n}; lower it in {Path(__file__).name}")
    if not problems:
        total = sum(counts.values())
        print(f"✓ the name lives in brand.py ({total} known spot(s) left; --list shows them)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
