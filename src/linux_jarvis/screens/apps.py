"""``jarvis apps``: change what each app and site allows (plan 526-538; P2, P5). Owner: setup (K05).

    35 apps and 2 sites. 1 is waiting for your answer.

      App                   Permission                Used
    › Figma                 Waiting for you           now
      Firefox               Allowed                   now
      WhatsApp              Only when I ask           today
      Bitwarden             Blocked                   yesterday
      meubanco.com.br       Blocked                   site

      ↑↓ choose      ←→ change   / search    Enter saves     Esc quits

Talks to the daemon only (``screens/__init__.py``):

* ``apps`` (policy) ``action="list"`` -> ``{"mode", "apps": {id: perm}, "sites": {host: perm},
  "pending": [id], "used": {id: epoch}}`` (``pending`` and ``used`` optional);
  ``action="set"`` with ``apps``/``sites`` (only what changed) and ``first_run`` ->
  ``{"message", "changed", "pending"?}``: ``pending`` is true when a loosening waits for the
  click on policy's notification, and ``message`` then says so.
* ``setup`` (setup) ``refresh=false`` -> the cached first analysis, for names and usage.

Only the harness writes apps.toml (plan 389-391): this screen never touches the file.
"""

from __future__ import annotations

import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from typing import Any, ClassVar

from rich.table import Table
from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding, BindingType
from textual.widgets import Input, Static

from linux_jarvis import errors, i18n
from linux_jarvis.i18n import t
from linux_jarvis.paths import Paths

Call = Callable[..., Any]

PERMISSIONS = ("allowed", "on_request", "blocked")
PENDING = "pending"
STYLES = {"allowed": "green", "on_request": "yellow", "blocked": "red", PENDING: "bold magenta"}

i18n.register(
    "screens.apps",
    {
        "en": {
            "perm.allowed": "Allowed",
            "perm.on_request": "Only when I ask",
            "perm.blocked": "Blocked",
            "perm.pending": "Waiting for you",
            "apps.header": "{apps} apps and {sites}. {waiting}",
            "apps.header.none": "{apps} apps and {sites}.",
            "apps.sites.one": "1 site",
            "apps.sites.many": "{n} sites",
            "apps.waiting.one": "1 is waiting for your answer.",
            "apps.waiting.many": "{n} are waiting for your answer.",
            "apps.col.app": "App",
            "apps.col.permission": "Permission",
            "apps.col.used": "Used",
            "apps.used.now": "now",
            "apps.used.today": "today",
            "apps.used.yesterday": "yesterday",
            "apps.used.days": "{days} days ago",
            "apps.used.site": "site",
            "apps.keys": "↑↓ choose      ←→ change   / search    Enter saves     Esc quits",
            "apps.search": "Search: ",
            "apps.no_match": "No app matches “{query}”.",
            "apps.saved.one": "Saved 1 change.",
            "apps.saved.many": "Saved {n} changes.",
            "apps.saved.none": "Nothing changed.",
        },
        "pt": {
            "perm.allowed": "Liberado",
            "perm.on_request": "Só quando eu pedir",
            "perm.blocked": "Bloqueado",
            "perm.pending": "Esperando você",
            "apps.header": "{apps} apps e {sites}. {waiting}",
            "apps.header.none": "{apps} apps e {sites}.",
            "apps.sites.one": "1 site",
            "apps.sites.many": "{n} sites",
            "apps.waiting.one": "1 espera a sua resposta.",
            "apps.waiting.many": "{n} esperam a sua resposta.",
            "apps.col.app": "App",
            "apps.col.permission": "Permissão",
            "apps.col.used": "Usado",
            "apps.used.now": "agora",
            "apps.used.today": "hoje",
            "apps.used.yesterday": "ontem",
            "apps.used.days": "há {days} dias",
            "apps.used.site": "site",
            "apps.keys": "↑↓ escolhe      ←→ muda   / busca    Enter salva     Esc sai",
            "apps.search": "Busca: ",
            "apps.no_match": "Nenhum app com “{query}”.",
            "apps.saved.one": "Salvei 1 mudança.",
            "apps.saved.many": "Salvei {n} mudanças.",
            "apps.saved.none": "Nada mudou.",
        },
    },
)


def default_call(cmd: str, **args: Any) -> Any:
    from linux_jarvis import protocol

    return protocol.call(cmd, timeout=30.0, **args)


@dataclass
class Row:
    key: str  # desktop-file id or site host
    name: str
    permission: str  # one of PERMISSIONS or PENDING
    original: str
    used: str
    site: bool = False
    rank: float = 0.0

    @property
    def changed(self) -> bool:
        return self.permission != self.original and self.permission != PENDING


def used_label(last_seen: float, now: float | None = None) -> str:
    if not last_seen:
        return ""
    now = time.time() if now is None else now
    if now - last_seen < 600:
        return t("apps.used.now")
    days = (date.fromtimestamp(now) - date.fromtimestamp(last_seen)).days
    if days <= 0:
        return t("apps.used.today")
    if days == 1:
        return t("apps.used.yesterday")
    return t("apps.used.days", days=days)


def build_rows(policy: dict[str, Any], analysis: dict[str, Any] | None, now: float | None = None) -> list[Row]:
    """Every app the analysis found plus every entry of apps.toml; sites at the end."""
    saved: dict[str, str] = dict(policy.get("apps") or {})
    pending = set(policy.get("pending") or [])
    used_by_policy: dict[str, float] = dict(policy.get("used") or {})
    rows: dict[str, Row] = {}
    for app in (analysis or {}).get("apps", []):
        key = str(app["id"])
        perm = saved.get(key, PENDING)
        seen = float(used_by_policy.get(key) or app.get("last_seen") or 0)
        rows[key] = Row(key, str(app.get("name") or key), perm, perm, used_label(seen, now), rank=seen)
    for key, perm in saved.items():
        if key not in rows:
            seen = float(used_by_policy.get(key) or 0)
            rows[key] = Row(key, key, perm, perm, used_label(seen, now), rank=seen)
    for key in pending:
        if key in rows:
            rows[key].permission = rows[key].original = PENDING
        else:
            rows[key] = Row(key, key, PENDING, PENDING, t("apps.used.now"), rank=time.time())
    ordered = sorted(rows.values(), key=lambda r: (r.permission != PENDING, -r.rank, r.name.lower()))
    sites = [
        Row(host, host, perm, perm, t("apps.used.site"), site=True)
        for host, perm in sorted((policy.get("sites") or {}).items())
    ]
    return ordered + sites


def cycle(permission: str, step: int) -> str:
    if permission == PENDING:
        return PERMISSIONS[0] if step > 0 else PERMISSIONS[-1]
    return PERMISSIONS[(PERMISSIONS.index(permission) + step) % len(PERMISSIONS)]


def changes(rows: list[Row]) -> tuple[dict[str, str], dict[str, str]]:
    apps = {r.key: r.permission for r in rows if r.changed and not r.site}
    sites = {r.key: r.permission for r in rows if r.changed and r.site}
    return apps, sites


def _plural(key: str, n: int) -> str:
    return t(f"{key}.one") if n == 1 else t(f"{key}.many", n=n)


def header_text(rows: list[Row]) -> str:
    n_apps = sum(not r.site for r in rows)
    sites = _plural("apps.sites", sum(r.site for r in rows))
    waiting = sum(r.permission == PENDING for r in rows)
    if waiting:
        return t("apps.header", apps=n_apps, sites=sites, waiting=_plural("apps.waiting", waiting))
    return t("apps.header.none", apps=n_apps, sites=sites)


def render_table(rows: list[Row], cursor: int, height: int) -> Table:
    """The visible window of the list, cursor always in view. Fits 80 columns."""
    table = Table.grid(padding=(0, 1))
    table.add_column(width=1)
    table.add_column(width=24, no_wrap=True, overflow="ellipsis")
    table.add_column(width=28, no_wrap=True)
    table.add_column(width=16, no_wrap=True)
    table.add_row("", Text(t("apps.col.app"), style="bold"), Text(t("apps.col.permission"), style="bold"),
                  Text(t("apps.col.used"), style="bold"))  # fmt: skip
    height = max(1, height)
    start = min(max(0, cursor - height // 2), max(0, len(rows) - height))
    for i, row in enumerate(rows[start : start + height], start):
        mark = "›" if i == cursor else " "
        perm = Text(t(f"perm.{row.permission}"), style=STYLES.get(row.permission, ""))
        if row.changed:
            perm.append(" *", style="bold")
        style = "reverse" if i == cursor else ""
        table.add_row(Text(mark, style="bold"), Text(row.name, style=style), perm, Text(row.used, style="dim"))
    return table


class AppsApp(App[int]):
    """The list. ``first_run`` starts from the suggestions and saves every row on Enter."""

    AUTO_FOCUS = None
    CSS = """
    Screen { background: ansi_default; }
    #header { padding: 1 1 0 1; }
    #table { padding: 1 0 0 1; height: 1fr; }
    #footer { padding: 0 1 1 1; }
    #search { display: none; border: none; height: 1; padding: 0 1; }
    #search.visible { display: block; }
    """
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("up", "move(-1)", show=False, priority=True),
        Binding("down", "move(1)", show=False, priority=True),
        Binding("pageup", "move(-10)", show=False, priority=True),
        Binding("pagedown", "move(10)", show=False, priority=True),
        Binding("left", "change(-1)", show=False, priority=True),
        Binding("right", "change(1)", show=False, priority=True),
        Binding("slash", "search", show=False),
        Binding("enter", "save", show=False, priority=True),
        Binding("escape", "leave", show=False, priority=True),
    ]

    def __init__(self, rows: list[Row], call: Call, *, first_run: bool = False) -> None:
        super().__init__(ansi_color=True)
        self.all_rows = rows
        self.daemon = call
        self.first_run = first_run
        self.search_text = ""
        self.cursor = 0
        self.note = ""
        self.save_result: dict[str, Any] | None = None
        self.error: errors.JarvisError | None = None
        self.saved = 0

    # ----------------------------------------------------------------- view

    @property
    def rows(self) -> list[Row]:
        q = self.search_text.lower()
        return [r for r in self.all_rows if q in r.name.lower() or q in r.key.lower()] if q else self.all_rows

    def compose(self) -> ComposeResult:
        yield Static(id="header")
        yield Static(id="table")
        yield Input(id="search", placeholder=t("apps.search"))
        yield Static(id="footer")

    def on_mount(self) -> None:
        self.set_focus(None)  # the search box takes focus only after "/"
        self.refresh_view()

    def on_resize(self) -> None:
        self.refresh_view()

    def refresh_view(self) -> None:
        rows = self.rows
        self.cursor = min(self.cursor, max(0, len(rows) - 1))
        self.query_one("#header", Static).update(Text(header_text(self.all_rows), style="bold"))
        height = max(3, self.size.height - 7)
        body: Any = (
            render_table(rows, self.cursor, height) if rows else Text(t("apps.no_match", query=self.search_text))
        )
        self.query_one("#table", Static).update(body)
        footer = Text(t("apps.keys"), style="dim")
        if self.note:
            footer = Text(self.note + "\n").append(footer)
        self.query_one("#footer", Static).update(footer)

    # ----------------------------------------------------------------- actions

    def action_move(self, step: int) -> None:
        if self._searching():
            return
        self.cursor = max(0, min(len(self.rows) - 1, self.cursor + step))
        self.refresh_view()

    def action_change(self, step: int) -> None:
        rows = self.rows
        if self._searching() or not rows:
            return
        row = rows[self.cursor]
        row.permission = cycle(row.permission, step)
        self.refresh_view()

    def action_search(self) -> None:
        box = self.query_one("#search", Input)
        box.add_class("visible")
        box.value = self.search_text
        box.focus()

    def _searching(self) -> bool:
        return self.query_one("#search", Input).has_focus

    def _close_search(self, keep: bool) -> None:
        box = self.query_one("#search", Input)
        if not keep:
            self.search_text = ""
        box.remove_class("visible")
        self.set_focus(None)
        self.refresh_view()

    def on_input_changed(self, event: Input.Changed) -> None:
        self.search_text = event.value
        self.cursor = 0
        self.refresh_view()

    def action_leave(self) -> None:
        if self._searching():
            self._close_search(keep=False)
            return
        self.exit(1)

    def action_save(self) -> None:
        if self._searching():
            self._close_search(keep=True)
            return
        if self.first_run:
            apps = {r.key: r.permission for r in self.all_rows if not r.site and r.permission != PENDING}
            sites = {r.key: r.permission for r in self.all_rows if r.site}
        else:
            apps, sites = changes(self.all_rows)
        if not apps and not sites and not self.first_run:
            self.note = t("apps.saved.none")
            self.exit(0)
            return
        try:
            self.save_result = self.daemon("apps", action="set", apps=apps, sites=sites, first_run=self.first_run) or {}
        except errors.JarvisError as exc:
            self.error = exc
            self.exit(1)
            return
        self.saved = len(apps) + len(sites)
        self.exit(0)


def summary_after_save(app: AppsApp) -> str:
    if app.error is not None:
        return ""
    if not app.saved:
        return t("apps.saved.none")
    reply = app.save_result or {}
    if reply.get("pending"):  # part of it waits for the click; policy's message says what
        return str(reply.get("message") or "")
    changed = int(reply.get("changed", app.saved))
    return _plural("apps.saved", changed) if changed else t("apps.saved.none")


def load_rows(call: Call) -> list[Row]:
    policy = call("apps", action="list") or {}
    try:
        cached = (call("setup", refresh=False) or {}).get("analysis")
    except errors.JarvisError:
        cached = None  # the setup subsystem is down: names come from apps.toml alone
    return build_rows(policy, cached)


def print_plain(rows: list[Row]) -> int:
    """No terminal (a pipe or a script): print the list instead of the screen, which would
    wait forever for keys."""
    print(header_text(rows))
    for row in rows:
        print(f"{row.name:<24.24} {t(f'perm.{row.permission}'):<28} {row.used}".rstrip())
    return 0


def run(paths: Paths, call: Call | None = None) -> int:
    call = call or default_call
    if not sys.stdout.isatty() or not sys.stdin.isatty():
        return print_plain(load_rows(call))
    app = AppsApp(load_rows(call), call)
    code = app.run() or 0
    if app.error is not None:
        raise app.error
    message = summary_after_save(app) if code == 0 else ""
    if message:
        print(message)
    return int(code)
