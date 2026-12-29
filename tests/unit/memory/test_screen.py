from __future__ import annotations

from typing import Any

from linux_jarvis.memory.api import Recipe
from linux_jarvis.memory.recipes import RecipeFiles
from linux_jarvis.memory.store import MemoryCore
from linux_jarvis.paths import Paths
from linux_jarvis.screens import memory as screen


def _seed(jpaths: Paths) -> tuple[str, str]:
    core = MemoryCore(jpaths)
    a = core.remember("A reunião de equipe é na segunda", kind="fact", about="time", source="voice")
    b = core.remember("Ana is a designer", kind="fact", about="Ana", source="cli")
    RecipeFiles(core.files.root / "recipes", core.conn).save(Recipe("hello", [{"run": {"command": "echo hi"}}]))
    core.close()
    return a.id, b.id


def _rows(app: Any, table: str) -> list[list[str]]:
    from textual.widgets import DataTable

    t = app.query_one(table, DataTable)
    return [[str(c) for c in t.get_row_at(i)] for i in range(t.row_count)]


async def test_lists_searches_edits_forgets_and_undoes(jpaths: Paths) -> None:
    meeting, ana = _seed(jpaths)
    app = screen.build_app(jpaths)
    async with app.run_test(size=(120, 30)) as pilot:
        assert len(_rows(app, "#items-table")) == 2
        assert _rows(app, "#recipes-table") == [["hello", "0", "ready"]]
        # Search ignores accents.
        await pilot.click("#search")
        await pilot.press(*"reuniao")
        await pilot.pause()
        assert [r[2] for r in _rows(app, "#items-table")] == ["A reunião de equipe é na segunda"]
        # Edit the selected item.
        app.query_one("#items-table").focus()
        await pilot.press("e")
        await pilot.pause()
        edit = app.screen.query_one("#edit-input")
        edit.value = "A reunião de equipe é na terça"
        await pilot.press("enter")
        await pilot.pause()
        assert app.core.get(meeting).body == "A reunião de equipe é na terça"
        # Undo puts the old text back.
        await pilot.press("u")
        await pilot.pause()
        assert app.core.get(meeting).body == "A reunião de equipe é na segunda"
        # Forget needs d twice.
        await pilot.press("d")
        await pilot.pause()
        assert app.core.get(meeting) is not None
        await pilot.press("d")
        await pilot.pause()
        assert app.core.get(meeting) is None and app.core.get(ana) is not None
        status = str(app.query_one("#status").render())
        assert "Forgotten" in status
    # Changes are on disk for the daemon's watcher.
    assert "reunião" not in (jpaths.memory_dir / "facts.md").read_text()


async def test_week_tab_lists_changes(jpaths: Paths) -> None:
    _seed(jpaths)
    app = screen.build_app(jpaths)
    async with app.run_test(size=(120, 30)):
        rows = _rows(app, "#week-table")
        assert [r[0] for r in rows] == ["1", "2"] and rows[0][1].startswith("added fact (time)")


def test_plain_output_without_a_terminal(jpaths: Paths, capsys: Any) -> None:
    _seed(jpaths)
    assert screen.run(jpaths, "reuniao") == 0
    out = capsys.readouterr().out
    assert "A reunião de equipe" in out and "Ana" not in out
