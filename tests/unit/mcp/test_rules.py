from __future__ import annotations

import os
import stat
import sys
from pathlib import Path

import pytest

from linux_jarvis import cli
from linux_jarvis.errors import JarvisError
from linux_jarvis.integrations.mcp import rules
from linux_jarvis.paths import Paths
from tests.unit.mcp.helpers import Scripted


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def test_rules_md_goes_first_then_matching_files(jpaths: Paths) -> None:
    assert rules.rules_for(jpaths, app=None, site=None, servers=[]) == ""
    _write(jpaths.rules_file, "# Your rules. Plain text for Claude, read before every request.\n")
    assert rules.rules_for(jpaths, app=None, site=None, servers=[]) == ""  # only the placeholder
    _write(jpaths.rules_file, "- Tasks live in Plane.\n- Nunca marque reunião antes das 10:00.\n")
    _write(jpaths.rules_dir / "meet.md", "- Mute on join.")
    _write(jpaths.rules_dir / "plane.md", "- Always set a due date.")
    _write(jpaths.rules_dir / "nautilus.md", "- Never empty the trash.")
    _write(jpaths.rules_dir / "outline.md", "- Not in use.")
    text = rules.rules_for(jpaths, app="org.gnome.Nautilus", site="meet.google.com", servers=["plane"])
    assert text.startswith("# The user's rules")
    assert "only make limits stricter" in text
    order = [text.index(s) for s in ("Tasks live", "10:00", "Never empty", "Mute on join", "due date")]
    assert order == sorted(order)
    assert "Not in use" not in text
    assert "## Rules for meet (rules/meet.md)" in text


def test_unsafe_names_are_ignored(jpaths: Paths) -> None:
    _write(jpaths.config_dir / "secret.md", "nope")
    assert rules.candidates(app="../secret", site=None, servers=["../../x", "ok"]) == ["ok"]
    assert rules.rules_for(jpaths, app="../secret", site=None, servers=["../secret"]) == ""


def test_big_files_are_cut(jpaths: Paths) -> None:
    _write(jpaths.rules_file, "x" * (rules.MAX_FILE * 2))
    assert len(rules.rules_for(jpaths, app=None, site=None, servers=[])) < rules.MAX_FILE + 300


async def test_create_rule_writes_only_after_yes(jpaths: Paths) -> None:
    no = Scripted("no")
    assert not await rules.create_rule(jpaths, "nada de reunião na sexta à tarde", no)
    assert not jpaths.rules_file.exists()
    assert no.questions[0].title == "Save this rule?"
    assert no.questions[0].fields == {"Rule": "nada de reunião na sexta à tarde", "File": "rules.md"}

    assert await rules.create_rule(jpaths, "  nada de reunião\n na sexta à tarde ", Scripted("yes"))
    assert await rules.create_rule(jpaths, "only English in Outline", Scripted("yes"), target="outline")
    assert jpaths.rules_file.read_text() == "- nada de reunião na sexta à tarde\n"
    assert stat.S_IMODE(jpaths.rules_file.stat().st_mode) == 0o600
    assert (jpaths.rules_dir / "outline.md").read_text() == "- only English in Outline\n"
    assert "nada de reunião" in rules.rules_for(jpaths, app=None, site=None, servers=[])

    with pytest.raises(JarvisError):
        await rules.create_rule(jpaths, "   ", Scripted("yes"))
    with pytest.raises(JarvisError):
        await rules.create_rule(jpaths, "x", Scripted("yes"), target="../../etc")


def test_jarvis_rules_opens_the_editor(jpaths: Paths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``jarvis rules`` (cli._open_rules) creates rules.md and runs $EDITOR on it. Fake editor."""
    seen = tmp_path / "seen.txt"
    editor = tmp_path / "fake-editor"
    editor.write_text(f"#!{sys.executable}\nimport sys, pathlib\npathlib.Path({str(seen)!r}).write_text(sys.argv[1])\n")
    editor.chmod(0o700)
    monkeypatch.delenv("VISUAL", raising=False)
    monkeypatch.setenv("EDITOR", str(editor))
    assert cli._open_rules() == 0
    assert seen.read_text() == str(jpaths.rules_file)
    assert jpaths.rules_file.exists() and os.stat(jpaths.rules_file).st_mode & 0o077 == 0
