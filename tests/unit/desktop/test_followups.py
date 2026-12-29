"""Wave 3 follow-ups: the password step (S2), form fields in questions (E2/E4), link
fields in open, and the events desktop posts for watch and the tray. No desktop."""

from __future__ import annotations

import asyncio
import datetime as dt
from types import SimpleNamespace
from typing import Any

import pytest

from linux_jarvis import tools
from linux_jarvis.core.events import (
    ActiveWindowChanged,
    EventBus,
    FullscreenChanged,
    InputInUse,
    ScreenError,
    UserTyped,
)
from linux_jarvis.desktop import atspi, forms
from linux_jarvis.desktop import backend as backend_mod
from linux_jarvis.desktop.model import Element
from linux_jarvis.desktop.windows import Watcher
from linux_jarvis.integrations.vault.api import Credentials, LoginCandidate
from linux_jarvis.integrations.vault.backend import RbwVault, SaveTarget
from linux_jarvis.policy.types import Category, StubPolicy
from tests import fakes
from tests.unit.desktop import fake_tree as ft
from tests.unit.desktop.test_backend import setup  # noqa: F401 - the fixture


class S2Vault(RbwVault):
    """The vault's S2 entry points, recorded; never rbw."""

    def __init__(self) -> None:  # no rbw, no clipboard
        self.calls: list[tuple[str, Any]] = []
        self.creds: Credentials | None = None

    async def find_login(self, url: str) -> LoginCandidate | None:
        return LoginCandidate("mail.google.com", "Gmail work", "id1") if "mail.google.com" in url else None

    async def credentials(self, candidate: LoginCandidate) -> Credentials:
        return Credentials("ana", bytearray(b"secret"))

    async def copy_password(self, candidate: LoginCandidate) -> str:
        self.calls.append(("copy", candidate.item_id))
        return "password copied; the clipboard clears in 30 s"

    async def generate_password(self, *, length: int = 24, save: SaveTarget | None = None) -> Credentials:
        self.calls.append(("generate", save))
        self.creds = Credentials("", bytearray(b"N3w-pass!"))
        return self.creds

    async def save_clipboard_password(self, target: SaveTarget) -> str:
        self.calls.append(("save", target))
        return f"password saved in the vault as {target.name!r}"


class Urls:
    """A browser whose tab moves on: one address per call, the last one repeats."""

    def __init__(self, *urls: str) -> None:
        self.urls = list(urls)

    async def current_url(self, window: Any) -> str | None:
        return self.urls.pop(0) if len(self.urls) > 1 else self.urls[0]


GMAIL = "https://mail.google.com/mail/u/0/#inbox"


# ---------------------------------------------------------------- password step (S2, K27)


async def test_password_copy_asks_like_a_login_and_shows_nothing(setup) -> None:  # noqa: F811
    desk, host = setup
    vault = S2Vault()
    host.backends.register("vault", vault)
    desk.add("Inbox - Gmail", ft.window("Inbox - Gmail", ft.button("Entrar")), "firefox", 40)
    res = await tools.call("act", {"steps": [{"password": "copy"}]})  # no look needed: the window is not touched
    assert res.ok, res
    assert res.text == "password copied; the clipboard clears in 30 s"
    assert vault.calls == [("copy", "id1")] and desk.tree.calls == []
    action = host.policy.calls[-1]
    assert action.category is Category.LOGIN and action.site == "mail.google.com"
    assert action.fields["Site"] == "mail.google.com" and action.fields["Login"] == "Gmail work"


async def test_password_save_writes_a_new_item_for_this_site(setup) -> None:  # noqa: F811
    desk, host = setup
    vault = S2Vault()
    host.backends.register("vault", vault)
    desk.add("Inbox - Gmail", ft.window("Inbox - Gmail"), "firefox", 41)
    res = await tools.call("act", {"steps": [{"password": "save"}]})
    assert res.ok and res.text == "password saved in the vault as 'mail.google.com'"
    (kind, target), *_ = vault.calls
    assert kind == "save" and target.name == "mail.google.com" and target.url == GMAIL
    action = host.policy.calls[-1]
    assert action.category is Category.SEND_CHANGE and action.fields["Saves as"] == "mail.google.com"


async def test_password_generate_fills_the_new_and_confirm_fields_only(setup) -> None:  # noqa: F811
    desk, host = setup
    vault = S2Vault()
    host.backends.register("vault", vault)
    current = ft.field_("Senha atual", password=True)
    new, again = ft.field_("Nova senha", password=True), ft.field_("Confirmar senha", password=True)
    desk.add("Conta - Gmail", ft.window("Conta - Gmail", current, new, again, ft.button("Salvar")), "firefox", 42)
    await tools.call("look", {})
    res = await tools.call("act", {"steps": [{"password": "generate"}, {"click": 4}]})
    assert res.ok, res
    assert new.text == "N3w-pass!" and again.text == "N3w-pass!" and current.text == ""
    assert "[0] ok: new password filled and saved in the vault" in res.text and "N3w-pass" not in res.text
    assert vault.creds is not None and vault.creds.password == bytearray()  # wiped
    assert desk.clipboard.history == []  # never the clipboard
    action = host.policy.calls[-1]
    assert action.category is Category.SEND_CHANGE and action.site == "mail.google.com"


async def test_password_generate_without_a_password_field_saves_nothing(setup) -> None:  # noqa: F811
    desk, host = setup
    vault = S2Vault()
    host.backends.register("vault", vault)
    desk.add("Inbox - Gmail", ft.window("Inbox - Gmail", ft.button("Salvar")), "firefox", 43)
    await tools.call("look", {})
    asked = len(host.policy.calls)
    res = await tools.call("act", {"steps": [{"password": "generate"}]})
    assert not res.ok and "no password field" in res.reason
    assert vault.calls == [] and len(host.policy.calls) == asked  # refused before the question


@pytest.mark.parametrize(
    ("steps", "reason"),
    [
        ([{"password": "show"}], 'one {"password": "copy|generate|save"} step per call'),
        ([{"password": "copy"}, {"password": "save"}], "one {"),
        ([{"password": "copy"}, {"click": 1}], "goes alone"),
        ([{"password": "generate"}, {"login": True}], "cannot share a call"),
    ],
)
async def test_password_step_shapes(setup, steps: list[dict[str, Any]], reason: str) -> None:  # noqa: F811
    desk, host = setup
    host.backends.register("vault", S2Vault())
    desk.add("Inbox - Gmail", ft.window("Inbox - Gmail"), "firefox", 44)
    res = await tools.call("act", {"steps": steps})
    assert not res.ok and reason in res.reason and host.policy.calls == []


async def test_password_step_needs_the_running_vault_and_the_same_page(setup) -> None:  # noqa: F811
    desk, host = setup
    desk.add("Inbox - Gmail", ft.window("Inbox - Gmail"), "firefox", 45)
    res = await tools.call("act", {"steps": [{"password": "copy"}]})  # the fake vault is not RbwVault
    assert not res.ok and res.reason == "the vault is not running"
    vault = S2Vault()
    host.backends.register("vault", vault)
    host.backends.register("browser", Urls(GMAIL, GMAIL, "https://evil.example/login"))
    res = await tools.call("act", {"steps": [{"password": "copy"}]})
    assert not res.ok and "the page changed before the password step ran" in res.reason and vault.calls == []


async def test_login_permission_uses_the_address_that_chose_the_item(setup) -> None:  # noqa: F811
    """B8: site_of read one host, find_login another; the question and the permission use
    the item's host."""
    desk, host = setup
    pw = ft.field_("Senha", password=True)
    desk.add("Login", ft.window("Login", ft.field_("E-mail"), pw), "firefox", 46)
    await tools.call("look", {})
    host.backends.register("browser", Urls("https://other.example/", GMAIL))
    res = await tools.call("act", {"steps": [{"login": True}]})
    assert res.ok, res
    action = host.policy.calls[-1]
    assert action.site == "mail.google.com" == action.fields["Site"]


# ---------------------------------------------------------------- questions show the real data (E2, E4)


async def test_open_of_a_compose_link_shows_recipients_subject_and_text(setup, monkeypatch) -> None:  # noqa: F811
    _desk, host = setup
    from linux_jarvis.desktop.api import OpenTarget
    from linux_jarvis.desktop.launch import _spec

    target = OpenTarget("url", "firefox", site="mail.google.com", summary="compose")
    monkeypatch.setattr(backend_mod.launch, "resolve", lambda t, a: _spec(target, ("firefox", t), "Firefox"))
    host.policy = StubPolicy()  # refuse: only the question matters
    link = "https://mail.google.com/mail/u/0/?view=cm&fs=1&to=ana@x.com&bcc=eve@y.com&su=Oi&body=Linha%201"
    res = await tools.call("open", {"target": link})
    assert not res.ok
    fields = host.policy.calls[-1].fields
    assert fields["To"] == "ana@x.com" and fields["Bcc"] == "eve@y.com"
    assert fields["Subject"] == "Oi" and fields["Text"] == "Linha 1" and fields["Open"] == link


def compose_box(subject: str, body: str, *recipients: ft.Node) -> ft.Node:
    text = ft.field_("Corpo da mensagem", body)
    text.el.multiline = True
    return ft.Node(
        Element("panel", "Nova mensagem"),
        [*recipients, ft.field_("Assunto", subject), text, ft.button("Enviar ‪(Ctrl-Enter)‬")],
    )


async def test_gmail_send_shows_who_gets_what(setup) -> None:  # noqa: F811
    desk, host = setup
    long_body = "Olá Ana, " + "segue o relatório. " * 30  # longer than one element keeps
    other = compose_box("Rascunho", "outro texto", ft.field_("Para", "zed@z.com"))
    mine = compose_box(
        "Relatório",
        long_body,
        ft.field_("Para destinatários", "ana@x.com"),
        ft.Node(Element("item", "Bia Lima <bia@y.com>")),
        ft.Node(Element("text", "Cco")),
        ft.Node(Element("item", "eve@hidden.com")),
    )
    desk.add("Inbox - Gmail", ft.window("Inbox - Gmail", other, mine), "firefox", 47)
    look = await tools.call("look", {})
    send = next(int(line[1:].split("]")[0]) for line in look.text.splitlines()[::-1] if "Enviar" in line)
    host.policy = StubPolicy()
    res = await tools.call("act", {"steps": [{"click": send}]})
    assert not res.ok
    fields = host.policy.calls[-1].fields
    assert fields["To"] == "ana@x.com,bia@y.com" and fields["Bcc"] == "eve@hidden.com" and "Cc" not in fields
    assert fields["Subject"] == "Relatório" and fields["Text"] == long_body.strip()  # whole, never cut
    assert "zed@z.com" not in str(fields)  # the other compose box is not this Send


async def test_gmail_send_that_cannot_be_read_says_so(setup) -> None:  # noqa: F811
    desk, host = setup
    desk.add("Inbox - Gmail", ft.window("Inbox - Gmail", ft.button("Enviar")), "firefox", 48)
    await tools.call("look", {})
    host.policy = StubPolicy()
    await tools.call("act", {"steps": [{"click": 1}]})
    assert "could not be read" in host.policy.calls[-1].fields["Check on screen"]


async def test_calendar_save_shows_date_time_and_guests(setup) -> None:  # noqa: F811
    desk, host = setup
    host.backends.register("browser", Urls("https://calendar.google.com/calendar/u/0/r/eventedit"))
    form = ft.Node(
        Element("panel", "Evento"),
        [
            ft.field_("Adicionar título", "Revisão do projeto"),
            ft.Node(Element("text", "Data de início")),
            ft.Node(Element("button", "28 de dez. de 2026")),
            ft.Node(Element("button", "Hora de início", value="10:00")),
            ft.Node(Element("button", "Hora de término", value="11:30")),
            ft.Node(Element("heading", "Convidados")),
            ft.Node(Element("item", "ana@x.com")),
            ft.button("Salvar"),
        ],
    )
    desk.add("Google Agenda", ft.window("Google Agenda", form), "firefox", 49)
    look = await tools.call("look", {})
    save = next(int(line[1:].split("]")[0]) for line in look.text.splitlines() if '"Salvar"' in line)
    host.policy = StubPolicy()
    await tools.call("act", {"steps": [{"click": save}]})
    fields = host.policy.calls[-1].fields
    assert fields["Event"] == "Revisão do projeto" and fields["Date"] == "2026-12-28"
    assert fields["Time"] == "10:00-11:30" and fields["Guests"] == "ana@x.com"


def test_dates_and_times_in_pt_and_en() -> None:
    today = dt.date(2026, 12, 20)
    assert forms.parse_date("seg., 28 de dez.", today) == dt.date(2026, 12, 28)
    assert forms.parse_date("3 de jan.", today) == dt.date(2027, 1, 3)  # the next one
    assert forms.parse_date("Monday, December 28, 2026", today) == dt.date(2026, 12, 28)
    assert forms.parse_date("28/12/2026", today) == dt.date(2026, 12, 28)
    assert forms.parse_date("amanhã", today) is None
    assert forms.parse_time("10:30pm") == dt.time(22, 30) and forms.parse_time("22h15") == dt.time(22, 15)
    assert forms.parse_time("12am") == dt.time(0, 0) and forms.parse_time("28") is None


# ---------------------------------------------------------------- events for watch and the tray


async def test_input_in_use_spans_the_portal_session(setup) -> None:  # noqa: F811
    desk, _host = setup
    desk.bus.bind(asyncio.get_running_loop())
    seen: list[bool] = []
    desk.bus.subscribe(InputInUse, lambda e: seen.append(e.active))
    desk.add("Game", ft.window("Game", ft.Node(Element("button", "Play"))), "org.example.Game", 50)  # no action
    desk.windows.wc = ft.FakeWC([ft.wc_win(8, 50, "Game", "org.example.Game", True, (0, 0, 400, 300))])
    desk.impl.actor.wc = desk.windows.wc  # type: ignore[assignment]
    await tools.call("look", {})
    res = await tools.call("act", {"steps": [{"click": 1}]})
    await desk.bus.drain()
    assert res.ok and "with the mouse" in res.text
    assert seen == [True, False]


async def test_typing_is_the_users_unless_act_just_wrote(setup) -> None:  # noqa: F811
    desk, _host = setup
    desk.bus.bind(asyncio.get_running_loop())
    typed: list[UserTyped] = []
    desk.bus.subscribe(UserTyped, typed.append)
    field = ft.field_("Nome")
    desk.add("Form", ft.window("Form", field), "org.example.App", 51)
    await tools.call("look", {})
    await tools.call("act", {"steps": [{"fill": 1, "text": "Ana"}]})
    desk.impl.user_typed()  # the app's text event for act's own fill
    await desk.bus.drain()
    assert typed == []
    desk.impl.typing_quiet_until = 0.0
    desk.impl.user_typed()
    await desk.bus.drain()
    assert len(typed) == 1


async def test_watcher_posts_site_and_fullscreen(jpaths) -> None:
    jpaths.apps_file.write_text('[apps]\nfirefox = "allowed"\n"org.bank.App" = "blocked"\n')
    wins = [ft.wc_win(1, 60, "Inbox - Gmail", "firefox", True, (0, 0, 800, 600))]
    wins[0]["fullscreen"] = False
    desk = ft.build(fakes.fake_backends(), jpaths, wc=ft.FakeWC(wins))
    desk.add("Inbox - Gmail", ft.window("Inbox - Gmail"), "firefox", 60)
    bus = EventBus(asyncio.get_running_loop())
    got: list[Any] = []
    bus.subscribe((ActiveWindowChanged, FullscreenChanged), got.append)
    w = Watcher(desk.windows, desk.store, bus, None, site=desk.impl.site_of)  # type: ignore[arg-type]
    try:
        await w.poll()
        wins[0]["fullscreen"] = True
        await w.poll()
        wins[0]["fullscreen"] = True
        await w.poll()  # no change, no event
        wins[0]["focus"] = False
        wins.append(ft.wc_win(2, 61, "Banco", "org.bank.App", True, (0, 0, 800, 600)) | {"fullscreen": False})
        await w.poll()
        await bus.drain()
    finally:
        desk.glib.stop()
    active = [e for e in got if isinstance(e, ActiveWindowChanged)]
    assert [(e.app, e.site) for e in active] == [("firefox", "mail.google.com"), ("org.bank.App", None)]
    full = [(e.fullscreen, e.app) for e in got if isinstance(e, FullscreenChanged)]
    assert full == [(False, "firefox"), (True, "firefox"), (False, "org.bank.App")]


async def test_alerts_become_screen_errors_for_readable_windows_only(jpaths) -> None:
    jpaths.apps_file.write_text('[apps]\n"org.gnome.TextEditor" = "allowed"\n"org.bank.App" = "blocked"\n')
    desk = ft.build(fakes.fake_backends(), jpaths)
    desk.add("notes.txt", ft.window("notes.txt"), "org.gnome.TextEditor", 70)
    desk.add("Banco", ft.window("Banco"), "org.bank.App", 71)
    desk.add("Figma", ft.window("Figma"), "com.figma.Desktop", 72)  # new app: not answered
    bus = EventBus(asyncio.get_running_loop())
    errors: list[ScreenError] = []
    bus.subscribe(ScreenError, errors.append)
    w = Watcher(desk.windows, desk.store, bus, None, redact=lambda s: s.replace("hunter2", "<secret>"))  # type: ignore[arg-type]
    try:
        await desk.windows.list()
        await w.alert(atspi.AlertSeen(70, "notes.txt", "alert", "Could not save: permission denied (hunter2)"))
        await w.alert(atspi.AlertSeen(70, "notes.txt", "dialog", "Could not save: permission denied (hunter2)"))
        await w.alert(atspi.AlertSeen(71, "Banco", "alert", "Erro no pagamento"))
        await w.alert(atspi.AlertSeen(72, "Figma", "alert", "Error"))
        await w.alert(atspi.AlertSeen(99, "?", "alert", "unknown process"))
        await bus.drain()
    finally:
        desk.glib.stop()
    assert len(errors) == 1  # the repeat (window:create + showing) counts once
    e = errors[0]
    assert (e.app, e.title, e.window_id) == ("org.gnome.TextEditor", "notes.txt", "a70.0")
    assert e.text == "Could not save: permission denied (<secret>)"


async def test_a_dialog_window_becomes_a_screen_error(jpaths, monkeypatch: pytest.MonkeyPatch) -> None:
    """GTK 4 dialogs are windows of their own and send no showing event: the poll finds them."""
    jpaths.apps_file.write_text('[apps]\n"org.gnome.Zenity" = "allowed"\n')
    monkeypatch.setattr(atspi, "alert_text", lambda ref: f"{ref.el.name} Erro: disco cheio")
    desk = ft.build(fakes.fake_backends(), jpaths)
    desk.add("Sync", ft.Node(Element("dialog", "Sync")), "org.gnome.Zenity", 80)
    desk.add("Main", ft.window("Main"), "org.gnome.Zenity", 80)
    bus = EventBus(asyncio.get_running_loop())
    errors: list[ScreenError] = []
    bus.subscribe(ScreenError, errors.append)
    w = Watcher(desk.windows, desk.store, bus, None, redact=lambda s: s)  # type: ignore[arg-type]
    try:
        await w.poll()
        await w.poll()  # seen already: once
        await bus.drain()
    finally:
        desk.glib.stop()
    assert [(e.title, e.window_id, e.text) for e in errors] == [("Sync", "a80.0", "Sync Erro: disco cheio")]


class _States:
    def __init__(self, *names: str) -> None:
        self.names = set(names)

    def contains(self, state: str) -> bool:
        return state in self.names


class _Obj:
    def __init__(self, role: str, name: str = "", *, children: tuple[_Obj, ...] = (), states: tuple[str, ...] = ()):
        self.role, self.name, self.children, self.states = role, name, list(children), states
        self.parent: Any = None
        for c in self.children:
            c.parent = self

    def get_role_name(self) -> str:
        return self.role

    def get_name(self) -> str:
        return self.name

    def get_child_count(self) -> int:
        return len(self.children)

    def get_child_at_index(self, i: int) -> _Obj:
        return self.children[i]

    def get_interfaces(self) -> list[str]:
        return []

    def get_parent(self) -> Any:
        return self.parent

    def get_state_set(self) -> _States:
        return _States(*self.states)

    def get_application(self) -> Any:
        return SimpleNamespace(get_name=lambda: "gnome-text-editor")

    def get_process_id(self) -> int:
        return 70


def test_event_tap_reports_typing_moments_and_alerts(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = SimpleNamespace(StateType=SimpleNamespace(FOCUSED="focused", EDITABLE="editable"))
    monkeypatch.setattr(atspi, "Atspi", fake)
    typed: list[int] = []
    alerts: list[atspi.AlertSeen] = []
    tap = atspi.EventTap(lambda: typed.append(1), alerts.append)
    field = _Obj("text", states=("focused", "editable"))
    label = _Obj("text", states=())
    tap._on_event(SimpleNamespace(type="object:text-changed:insert", source=field, detail1=0))
    tap._on_event(SimpleNamespace(type="object:text-changed:insert", source=field, detail1=0))  # within 0.5 s
    tap._on_event(SimpleNamespace(type="object:text-changed:insert", source=label, detail1=0))
    assert typed == [1]
    app = _Obj("application", "gnome-text-editor")
    box = _Obj("alert", "Could not save", children=(_Obj("label", "Permission denied"),))
    frame = _Obj("frame", "notes.txt", children=(box,))
    frame.parent = app
    tap._on_event(SimpleNamespace(type="object:state-changed:showing", source=box, detail1=1))
    tap._on_event(SimpleNamespace(type="object:state-changed:showing", source=box, detail1=0))  # hidden
    tap._on_event(SimpleNamespace(type="object:state-changed:showing", source=_Obj("menu"), detail1=1))
    assert alerts == [atspi.AlertSeen(70, "notes.txt", "alert", "Could not save Permission denied")]


class _Counting(_Obj):
    """A source that counts the calls made into it (each one a D-Bus round trip)."""

    def __init__(self, role: str, states: tuple[str, ...] = (), fail: Exception | None = None) -> None:
        super().__init__(role, states=states)
        self.calls = 0
        self.fail = fail

    def get_state_set(self) -> _States:
        self.calls += 1
        if self.fail is not None:
            raise self.fail
        return super().get_state_set()

    def get_role_name(self) -> str:
        self.calls += 1
        if self.fail is not None:
            raise self.fail
        return self.role


def test_event_tap_gates_time_before_calling_into_the_source(monkeypatch: pytest.MonkeyPatch) -> None:
    """integration.md "From core" 3: an event burst must not make one call per event."""
    fake = SimpleNamespace(StateType=SimpleNamespace(FOCUSED="focused", EDITABLE="editable"))
    monkeypatch.setattr(atspi, "Atspi", fake)
    clock = [100.0]
    monkeypatch.setattr(atspi.time, "monotonic", lambda: clock[0])
    typed: list[int] = []
    tap = atspi.EventTap(lambda: typed.append(1), lambda seen: None)
    log = _Counting("text")  # a log view that is not focused: never "typing"
    for _ in range(500):  # one burst, same instant
        tap._on_event(SimpleNamespace(type="object:text-changed:insert", source=log, detail1=0))
    assert log.calls == 1
    clock[0] += atspi.TYPING_CHECK_GAP
    field = _Counting("text", states=("focused", "editable"))
    tap._on_event(SimpleNamespace(type="object:text-changed:insert", source=field, detail1=0))
    assert typed == [1]
    menu = _Counting("menu item")
    for _ in range(500):
        tap._on_event(SimpleNamespace(type="object:state-changed:showing", source=menu, detail1=1))
    assert menu.calls == atspi.SHOWING_PER_SECOND
    clock[0] += 1.0
    hung = _Counting("menu item", fail=RuntimeError("Timeout was reached"))
    tap._on_event(SimpleNamespace(type="object:state-changed:showing", source=hung, detail1=1))
    tap._on_event(SimpleNamespace(type="object:text-changed:insert", source=hung, detail1=0))
    assert hung.calls == 1  # after a call that timed out, nothing is called for a while
    clock[0] += atspi.STALL_PAUSE
    tap._on_event(SimpleNamespace(type="object:text-changed:insert", source=field, detail1=0))
    assert typed == [1, 1]
