"""``jarvis memory``: show, search and fix what Jarvis remembers, recipes included (M5, M6).

A textual screen over the memory files (the source of truth) in this process: three
tabs (items, recipes, this week's changes), a search box that ignores accents, and
keys to edit (e), forget (d, twice), undo (u) and quit (q). The daemon's file
watcher picks up every change. Without a terminal (a pipe), it prints the items
that match ``query`` instead.
Owner: memory (K07, K26).
"""

from __future__ import annotations

import sys
import time
from typing import Any, ClassVar

from linux_jarvis import errors
from linux_jarvis.i18n import t
from linux_jarvis.memory import text as _text  # registers the strings
from linux_jarvis.memory.recipes import RecipeFiles
from linux_jarvis.memory.review import weekly_text
from linux_jarvis.memory.store import MemoryCore
from linux_jarvis.paths import Paths

_ = _text


def _date(ts: float) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(ts)) if ts else ""


def _items(core: MemoryCore, query: str) -> list[Any]:
    return core.recall(query, limit=200, touch=False) if query.strip() else core.listing(limit=500)


def print_plain(core: MemoryCore, query: str) -> int:
    for e in _items(core, query):
        about = f" {e.about}:" if e.about else ""
        print(f"{e.id}  [{e.kind}] {_date(e.updated)}{about} {e.body}")
    return 0


def build_app(paths: Paths, query: str = "") -> Any:
    """The textual App (built lazily: textual is heavy to import)."""
    from textual.app import App, ComposeResult
    from textual.binding import Binding, BindingType
    from textual.containers import Vertical
    from textual.coordinate import Coordinate
    from textual.screen import ModalScreen
    from textual.widgets import DataTable, Footer, Header, Input, Label, Static, TabbedContent, TabPane

    class EditScreen(ModalScreen[str | None]):
        BINDINGS: ClassVar[list[BindingType]] = [Binding("escape", "cancel", "Cancel")]

        def __init__(self, body: str) -> None:
            super().__init__()
            self.body = body

        def compose(self) -> ComposeResult:
            with Vertical(id="edit-box"):
                yield Label(t("memory.screen.edit_title"))
                yield Input(value=self.body, id="edit-input")

        def on_input_submitted(self, event: Input.Submitted) -> None:
            self.dismiss(event.value)

        def action_cancel(self) -> None:
            self.dismiss(None)

    class MemoryApp(App[int]):
        TITLE = t("memory.screen.title")
        CSS = """
        #edit-box { width: 80%; height: auto; padding: 1 2; border: round $accent; background: $panel; }
        EditScreen { align: center middle; }
        #status { height: 1; padding: 0 1; }
        """
        BINDINGS: ClassVar[list[BindingType]] = [
            Binding("e", "edit", t("memory.screen.edit")),
            Binding("d", "delete", t("memory.screen.delete")),
            Binding("u", "undo", t("memory.screen.undo")),
            Binding("q", "quit", t("memory.screen.quit")),
            Binding("slash", "focus_search", "/", show=False),
        ]

        def __init__(self) -> None:
            super().__init__()
            self.core = MemoryCore(paths.ensure())
            self.core.rebuild()
            self.recipes = RecipeFiles(self.core.files.root / "recipes", self.core.conn)
            self.query_text = query
            self._confirm_delete: str | None = None

        def compose(self) -> ComposeResult:
            yield Header()
            yield Input(value=self.query_text, placeholder=t("memory.screen.search"), id="search")
            with TabbedContent(initial="items"):
                with TabPane(t("memory.screen.items"), id="items"):
                    yield DataTable(id="items-table", cursor_type="row", zebra_stripes=True)
                with TabPane(t("memory.screen.recipes"), id="recipes"):
                    yield DataTable(id="recipes-table", cursor_type="row", zebra_stripes=True)
                with TabPane(t("memory.screen.week"), id="week"):
                    yield DataTable(id="week-table", cursor_type="row", zebra_stripes=True)
            yield Static("", id="status")
            yield Footer()

        def on_mount(self) -> None:
            items = self.query_one("#items-table", DataTable)
            items.add_columns(
                t("memory.screen.col_kind"),
                t("memory.screen.col_about"),
                t("memory.screen.col_text"),
                t("memory.screen.col_date"),
                t("memory.screen.col_from"),
            )
            self.query_one("#recipes-table", DataTable).add_columns(
                t("memory.screen.col_name"), t("memory.screen.col_runs"), t("memory.screen.col_state")
            )
            self.query_one("#week-table", DataTable).add_columns("#", t("memory.screen.col_change"))
            self.refresh_all()
            self.query_one("#items-table", DataTable).focus()

        # -------------------------------------------------------------- data

        def refresh_all(self) -> None:
            items = self.query_one("#items-table", DataTable)
            items.clear()
            for e in _items(self.core, self.query_text):
                items.add_row(e.kind, e.about or "", e.body, _date(e.updated), e.source, key=e.id)
            recipes = self.query_one("#recipes-table", DataTable)
            recipes.clear()
            for r in self.recipes.all():
                state = t("memory.screen.retired") if r.retired else t("memory.screen.ready")
                recipes.add_row(r.name, str(r.runs), state, key=r.name)
            week = self.query_one("#week-table", DataTable)
            week.clear()
            changes = self.core.week()
            for (c, _undone), line in zip(changes, weekly_text(changes).splitlines()[1:], strict=False):
                week.add_row(str(c.n), line.split(" ", 1)[1], key=str(c.n))

        def _selected(self, table_id: str) -> str | None:
            table = self.query_one(table_id, DataTable)
            if table.row_count == 0:
                return None
            key = table.coordinate_to_cell_key(Coordinate(table.cursor_row, 0)).row_key.value
            return str(key) if key is not None else None

        def _say(self, message: str) -> None:
            self.query_one("#status", Static).update(message)

        def _tab(self) -> str:
            return self.query_one(TabbedContent).active

        # -------------------------------------------------------------- actions

        def on_input_changed(self, event: Input.Changed) -> None:
            if event.input.id == "search":
                self.query_text = event.value
                self.refresh_all()

        def action_focus_search(self) -> None:
            self.query_one("#search", Input).focus()

        def action_edit(self) -> None:
            item_id = self._selected("#items-table") if self._tab() == "items" else None
            entry = self.core.get(item_id) if item_id else None
            if entry is None:
                return

            def done(value: str | None) -> None:
                if value is None or value.strip() == entry.body:
                    return
                try:
                    self.core.edit(entry.id, value)
                    self._say(t("memory.screen.saved"))
                except errors.JarvisError as exc:
                    self._say(f"{exc.what} {exc.fix}")
                self.refresh_all()

            self.push_screen(EditScreen(entry.body), done)

        def action_delete(self) -> None:
            if self._tab() == "recipes":
                name = self._selected("#recipes-table")
                if name and self._confirm_delete == f"r:{name}":
                    self.recipes.delete(name)
                    self._confirm_delete = None
                    self._say(t("memory.screen.deleted"))
                    self.refresh_all()
                elif name:
                    self._confirm_delete = f"r:{name}"
                    self._say(t("memory.screen.confirm_delete"))
                return
            item_id = self._selected("#items-table")
            if not item_id:
                return
            if self._confirm_delete != item_id:
                self._confirm_delete = item_id
                self._say(t("memory.screen.confirm_delete"))
                return
            self._confirm_delete = None
            self.core.forget(item_id)
            self._say(t("memory.screen.deleted"))
            self.refresh_all()

        def action_undo(self) -> None:
            n = self._selected("#week-table") if self._tab() == "week" else None
            try:
                change = self.core.undo(int(n) if n else None)
            except errors.JarvisError as exc:
                self._say(f"{exc.what} {exc.fix}" if n else t("memory.screen.nothing"))
                return
            entry = change.after or change.before
            self._say(t("memory.screen.undone", what=entry.body if entry else change.id))
            self.refresh_all()

        def on_unmount(self) -> None:
            self.core.close()

    return MemoryApp()


def run(paths: Paths, query: str = "") -> int:
    if not sys.stdout.isatty() or not sys.stdin.isatty():
        core = MemoryCore(paths.ensure())
        try:
            core.rebuild()
            return print_plain(core, query)
        finally:
            core.close()
    app = build_app(paths, query)
    app.run()
    return 0
