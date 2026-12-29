"""Only tools/ may call the modules that act on the computer (plan 1583-1584).

The rule, precisely. Let ACTING be these packages:

    linux_jarvis.desktop               (atspi, act, portal, windows, image)
    linux_jarvis.shell                 (sandbox, commands, terminal, claude_code)
    linux_jarvis.audio.capture         (app audio capture)
    linux_jarvis.integrations.vault    (rbw login)
    linux_jarvis.integrations.browser  (tab addresses, links)

For every module M in src/linux_jarvis and every module T that M imports (absolute or
relative ``import``/``from ... import``, including ``from pkg import submodule``) or
names in a string literal (``importlib.import_module("linux_jarvis.shell.x")``):
if T is inside an ACTING package P, the import is allowed only when

  1. M is inside P itself (a package may use its own internals), or
  2. M is inside linux_jarvis.tools, or
  3. M is linux_jarvis.daemon (the wiring: it loads ``P.service`` by name), or
  4. T is ``P.api`` (the contract: types and protocols, no behaviour).

Also, outside linux_jarvis.tools and outside the acting package itself, code must not
read an acting backend slot: an attribute access ``<x>.backends.<slot>`` with slot in
tools.backends.ACTING_SLOTS. Registering (``backends.register("shell", impl)``) is fine.

Finally, an acting package's ``__init__.py`` holds only its docstring (no imports), so
importing the package itself never pulls in behaviour.
"""

from __future__ import annotations

import ast
from pathlib import Path

from linux_jarvis.tools.backends import ACTING_SLOTS

SRC = Path(__file__).resolve().parents[1] / "src"
ROOT_PKG = "linux_jarvis"
ACTING = (
    "linux_jarvis.desktop",
    "linux_jarvis.shell",
    "linux_jarvis.audio.capture",
    "linux_jarvis.integrations.vault",
    "linux_jarvis.integrations.browser",
)
TOOLS = "linux_jarvis.tools"
WIRING = {"linux_jarvis.daemon"}


def module_name(path: Path) -> str:
    rel = path.relative_to(SRC).with_suffix("")
    parts = list(rel.parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def is_package(path: Path) -> bool:
    return path.name == "__init__.py"


def within(name: str, pkg: str) -> bool:
    return name == pkg or name.startswith(pkg + ".")


def exists_as_module(name: str) -> bool:
    base = SRC.joinpath(*name.split("."))
    return base.with_suffix(".py").exists() or (base / "__init__.py").exists()


def imported_names(path: Path) -> list[tuple[int, str]]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    mod = module_name(path)
    package = mod if is_package(path) else mod.rpartition(".")[0]
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found += [(node.lineno, alias.name) for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base_parts = package.split(".")
                base_parts = base_parts[: len(base_parts) - (node.level - 1)]
                base = ".".join(base_parts + ([node.module] if node.module else []))
            else:
                base = node.module or ""
            for alias in node.names:
                candidate = f"{base}.{alias.name}"
                found.append((node.lineno, candidate if exists_as_module(candidate) else base))
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            value = node.value
            if value.startswith(ROOT_PKG + ".") and all(p.isidentifier() for p in value.split(".")):
                found.append((node.lineno, value))
    return found


def acting_package(target: str) -> str | None:
    return next((p for p in ACTING if within(target, p)), None)


def allowed(mod: str, target: str, pkg: str) -> bool:
    return within(mod, pkg) or within(mod, TOOLS) or mod in WIRING or target == f"{pkg}.api"


def source_files() -> list[Path]:
    return sorted((SRC / ROOT_PKG).rglob("*.py"))


def test_only_tools_import_acting_modules() -> None:
    violations = []
    for path in source_files():
        mod = module_name(path)
        for lineno, target in imported_names(path):
            pkg = acting_package(target)
            if pkg and not allowed(mod, target, pkg):
                violations.append(f"{path.relative_to(SRC)}:{lineno} imports {target}")
    assert not violations, "only linux_jarvis.tools may use acting modules:\n" + "\n".join(violations)


def test_only_tools_read_acting_backend_slots() -> None:
    violations = []
    for path in source_files():
        mod = module_name(path)
        if within(mod, TOOLS) or acting_package(mod):
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Attribute) and node.attr in ACTING_SLOTS):
                continue
            owner = node.value
            owner_name = owner.attr if isinstance(owner, ast.Attribute) else getattr(owner, "id", "")
            if owner_name == "backends":
                violations.append(f"{path.relative_to(SRC)}:{node.lineno} reads backends.{node.attr}")
    assert not violations, "only linux_jarvis.tools may call acting backends:\n" + "\n".join(violations)


def test_acting_package_inits_have_no_imports() -> None:
    for pkg in ACTING:
        init = SRC.joinpath(*pkg.split("."), "__init__.py")
        assert init.exists(), f"{pkg} must be a package"
        tree = ast.parse(init.read_text(encoding="utf-8"))
        imports = [n for n in ast.walk(tree) if isinstance(n, ast.Import | ast.ImportFrom)]
        assert not imports, f"{init.relative_to(SRC)} must only hold its docstring"


def test_the_rule_catches_a_violation(tmp_path: Path) -> None:
    """Self-check: a watch module importing shell internals is flagged; api is fine."""
    assert acting_package("linux_jarvis.shell.sandbox") == "linux_jarvis.shell"
    assert not allowed("linux_jarvis.watch.look", "linux_jarvis.shell.sandbox", "linux_jarvis.shell")
    assert allowed("linux_jarvis.watch.look", "linux_jarvis.shell.api", "linux_jarvis.shell")
    assert allowed("linux_jarvis.tools.run", "linux_jarvis.shell.sandbox", "linux_jarvis.shell")
    assert allowed("linux_jarvis.shell.service", "linux_jarvis.shell.sandbox", "linux_jarvis.shell")
    assert not allowed("linux_jarvis.audio.mic", "linux_jarvis.audio.capture.parec", "linux_jarvis.audio.capture")
