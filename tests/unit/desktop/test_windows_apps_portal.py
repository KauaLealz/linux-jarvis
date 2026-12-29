from __future__ import annotations

import asyncio
from typing import Any

import pytest

from linux_jarvis.core.events import ActiveWindowChanged, AppWindowOpened, EventBus
from linux_jarvis.desktop import portal
from linux_jarvis.desktop.appid import app_id_from_unit
from linux_jarvis.desktop.apps import AppStore
from linux_jarvis.desktop.launch import _argv, unit_name
from linux_jarvis.desktop.portal import KeysError, Session, Stream, parse_keys
from linux_jarvis.desktop.windows import AppMeta, Watcher, _match_frame, _private
from linux_jarvis.policy.types import AppPermission, Mode, StubPolicy
from tests.unit.desktop import fake_tree as ft


@pytest.mark.parametrize(
    ("cgroup", "app"),
    [
        ("/user.slice/user@1000.service/app.slice/app-gnome-org.gnome.Calculator-4242.scope", "org.gnome.Calculator"),
        ("/user.slice/.../app.slice/app-flatpak-com.slack.Slack-123.scope", "com.slack.Slack"),
        ("/user.slice/.../app.slice/app-org.gnome.Nautilus@1a2b.service", "org.gnome.Nautilus"),
        ("/user.slice/.../app.slice/app-gnome-google\\x2dchrome-999.scope", "google-chrome"),
        (f"/user.slice/.../app.slice/{unit_name('google-chrome')}.scope", "google-chrome"),
        ("/user.slice/.../session.slice/org.gnome.Shell@wayland.service", None),
        (".../app.slice/snap.firefox.firefox-0b7e0f4e-1c1d-4b8a-9d0e-2f3a4b5c6d7e.scope", "firefox_firefox"),
        (".../app.slice/snap.firmware-updater.firmware-notifier.service", "firmware-updater_firmware-notifier"),
        ("0::/user.slice/.../app.slice/app-gnome-org.gnome.TextEditor-77.scope\n", "org.gnome.TextEditor"),
        ("", None),
        ("/user.slice/.../app.slice/app-x.scope", None),
    ],
)  # fmt: skip
def test_app_id_from_the_systemd_unit(cgroup: str, app: str | None) -> None:
    assert app_id_from_unit(cgroup) == app


def test_private_windows_are_recognized() -> None:
    firefox, chrome = AppMeta("firefox_firefox", "Firefox"), AppMeta("google-chrome", "Google Chrome")
    assert _private(firefox, "Nova aba — Navegação privativa do Mozilla Firefox")
    assert _private(chrome, "New Tab - Google Chrome (Incognito)")
    assert _private(chrome, "Nova guia - Google Chrome (Anônima)")
    assert _private(chrome, "Gmail - Google Chrome", "Gmail - Google Chrome (Modo anônimo)")  # frame name only
    assert _private(AppMeta("msedge", "Microsoft Edge"), "Bing [InPrivate]")
    assert not _private(chrome, "Inbox - Gmail")
    assert not _private(AppMeta("org.gnome.TextEditor", "Text Editor"), "notes on incognito (anônima)")


def test_flatpak_window_matches_by_title() -> None:
    from linux_jarvis.desktop.atspi import Frame

    slack, other = Frame("a10.0", "slack", 10, "Slack | general", True), Frame("a11.0", "x", 11, "Other", False)
    frames = [(slack, AppMeta("com.slack.Slack", "Slack")), (other, AppMeta("x", "X"))]
    assert _match_frame({"pid": 999, "title": "Slack | general"}, frames, "com.slack.Slack") is slack  # bwrap's pid
    assert _match_frame({"pid": 11, "title": "changed title"}, frames, "x") is other  # one frame of that pid


def test_a_window_never_gets_another_apps_frame() -> None:
    """An unnamed frame of another app (here a blocked one) must not match by title."""
    from linux_jarvis.desktop.atspi import Frame

    gnucash = Frame("a111.0", "gnucash", 111, "", True)
    firefox = Frame("a222.0", "Firefox", 222, "Relatório — Mozilla Firefox", False)
    frames = [(gnucash, AppMeta("gnucash", "GnuCash")), (firefox, AppMeta("firefox", "Firefox"))]
    win = {"title": "Relatório — Planilha", "pid": 999}
    assert _match_frame(win, frames, "org.libreoffice.LibreOffice") is None  # read fails with no_tree
    assert _match_frame({"title": "Relatório", "pid": 999}, frames, "org.libreoffice.LibreOffice") is None
    assert _match_frame({"title": "Relatório", "pid": 999}, frames, "firefox") is firefox  # same app: ok
    assert _match_frame({"title": "", "pid": 999}, frames, "gnucash") is None


def test_parse_keys_only_shortcuts() -> None:
    assert parse_keys("ctrl+s") == [[0xFFE3, ord("s")]]
    assert parse_keys("ctrl+shift+T Return") == [[0xFFE3, 0xFFE1, ord("t")], [0xFF0D]]
    assert parse_keys("c") == [[ord("c")]]
    assert parse_keys("Delete") == [[0xFFFF]] and parse_keys("space") == [[0x20]]
    for bad in ("hello", "^", "~", "ç", "ctrl+", "foo+s", "", "1 2 3 4 5 6", "a Return", "shift+a", "shift+1"):
        with pytest.raises(KeysError):
            parse_keys(bad)


@pytest.mark.parametrize(
    "combo", ["alt+F2", "alt+F1", "ctrl+alt+t", "ctrl+alt+Delete", "super", "super+l", "Super+Return", "alt+Tab",
              "alt+shift+Tab", "alt+Escape", "alt+space", "Print", "meta+a", "win+d", "control+alt+F3"],
)  # fmt: skip
def test_gnome_shell_shortcuts_are_refused(combo: str) -> None:
    with pytest.raises(KeysError, match="GNOME Shell shortcut"):
        parse_keys(combo)


class FakeBus:
    def __init__(self) -> None:
        self.calls: list[tuple[str, list[Any]]] = []

    async def call(self, dest: str, path: str, iface: str, member: str, sig: str = "", body: Any = None, **kw: Any):
        self.calls.append((member, body or []))
        return []


async def test_click_is_two_moves_then_press_and_release_after_20ms(monkeypatch: pytest.MonkeyPatch) -> None:
    bus = FakeBus()
    sleeps: list[float] = []
    real_sleep = asyncio.sleep

    async def fake_sleep(s: float) -> None:
        sleeps.append(s)
        await real_sleep(0)

    monkeypatch.setattr(portal.asyncio, "sleep", fake_sleep)
    s = Session(bus, "/session/1", Stream(node=42, x=100, y=0))  # type: ignore[arg-type]
    await s.click(150, 50)
    members = [m for m, _ in bus.calls]
    assert members == [
        "NotifyPointerMotionAbsolute",
        "NotifyPointerMotionAbsolute",
        "NotifyPointerButton",
        "NotifyPointerButton",
    ]
    assert bus.calls[1][1] == ["/session/1", {}, 42, 50.0, 50.0]  # stream-relative
    assert [b[-1] for m, b in bus.calls if m == "NotifyPointerButton"] == [1, 0]
    assert sleeps == [portal.PRESS_SECONDS] == [0.02]
    bus.calls.clear()
    await s.combo([0xFFE3, ord("v")])
    assert [b[2:] for _, b in bus.calls] == [[0xFFE3, 1], [ord("v"), 1], [ord("v"), 0], [0xFFE3, 0]]


def test_chromium_launch_gets_the_accessibility_flag() -> None:
    class Info:
        def get_commandline(self) -> str:
            return "/usr/bin/google-chrome-stable %U"

        def get_executable(self) -> str:
            return "/usr/bin/google-chrome-stable"

        def get_id(self) -> str:
            return "google-chrome.desktop"

    assert _argv(Info(), ["https://a.b"]) == [
        "/usr/bin/google-chrome-stable",
        "https://a.b",
        "--force-renderer-accessibility",
    ]


async def test_app_store_reads_and_writes_keeping_comments(jpaths) -> None:
    jpaths.apps_file.write_text('# my permissions\nmode = "balanced"\n\n[apps]\nfirefox = "allowed"  # browser\n')
    store = AppStore(jpaths.apps_file)
    assert store.permission("firefox") is AppPermission.ALLOWED and store.permission("figma") is None
    await store.set("figma", AppPermission.BLOCKED)
    text = jpaths.apps_file.read_text()
    assert "# my permissions" in text and "# browser" in text and 'figma = "blocked"' in text
    assert store.permission("figma") is AppPermission.BLOCKED


async def test_app_store_prefers_the_policy_engine(jpaths) -> None:
    jpaths.apps_file.write_text('[apps]\n"x" = "blocked"\n')
    seen: list[tuple[str, AppPermission | None, bool]] = []

    class Engine:  # PolicyQueries + PolicyControls, like the real engine
        mode = Mode.BALANCED
        mode_until = None

        def app_permission(self, app: str | None, site: str | None = None) -> AppPermission | None:
            return {"x": AppPermission.ON_REQUEST}.get(app or "")

        async def change_app(self, name: str, permission: AppPermission | None, **kw: Any) -> dict:
            seen.append((name, permission, kw.get("clicked", False)))
            return {}

        async def change_mode(self, *a: Any, **kw: Any) -> dict:
            return {}

        async def approve_list(self, *a: Any, **kw: Any) -> str | None:
            return None

    store = AppStore(jpaths.apps_file, lambda: Engine())
    # the engine answers, not the file (which says blocked)
    assert store.permission("x") is AppPermission.ON_REQUEST and store.permission("y") is None
    await store.set("y", AppPermission.ALLOWED)
    assert seen == [("y", AppPermission.ALLOWED, True)]
    assert jpaths.apps_file.read_text() == '[apps]\n"x" = "blocked"\n'  # desktop wrote nothing

    # The stub is neither protocol: policy is not running, so desktop reads and writes the file.
    stub = AppStore(jpaths.apps_file, lambda: StubPolicy())
    assert stub.permission("x") is AppPermission.BLOCKED
    await stub.set("y", AppPermission.ON_REQUEST)
    assert 'y = "on_request"' in jpaths.apps_file.read_text()


async def test_watcher_asks_once_and_nothing_is_read_before_the_answer(jpaths) -> None:
    jpaths.apps_file.write_text('[apps]\n"org.gnome.Calculator" = "allowed"\n')
    from tests import fakes

    desk = ft.build(fakes.fake_backends(), jpaths)
    desk.add("Calc", ft.window("Calc", ft.button("7")), "org.gnome.Calculator", 1)
    desk.add("Figma", ft.window("Figma", ft.button("Share")), "com.figma.Desktop", 2)
    bus = EventBus(asyncio.get_running_loop())
    events: list[AppWindowOpened] = []
    bus.subscribe(AppWindowOpened, events.append)
    gate = asyncio.Event()
    asked: list[str] = []

    class Asker:
        async def ask(self, app: str, label: str) -> AppPermission | None:
            asked.append(app)
            await gate.wait()
            return AppPermission.ON_REQUEST

    w = Watcher(desk.windows, desk.store, bus, Asker())
    try:
        await w.poll()
        await bus.drain()
        assert [(e.app, e.is_new) for e in events] == [("org.gnome.Calculator", False), ("com.figma.Desktop", True)]
        with pytest.raises(Exception, match="new app"):
            await desk.impl.window("Figma")
        assert (await desk.impl.window("Calc")).app == "org.gnome.Calculator"
        gate.set()
        await asyncio.sleep(0.05)
        assert 'com.figma.Desktop" = "on_request"' in jpaths.apps_file.read_text()
        assert (await desk.impl.window("Figma")).app == "com.figma.Desktop"
        desk.add("Figma 2", ft.window("Figma 2"), "com.figma.Desktop", 3)
        await w.poll()
        assert asked == ["com.figma.Desktop"]
    finally:
        await w.stop()
        desk.glib.stop()


async def test_first_analysis_left_for_later_asks_each_app(jpaths) -> None:
    """Plan 305: with no apps.toml (Esc on the first analysis) nothing is allowed and the
    user is asked when each app opens."""
    from tests import fakes

    assert not jpaths.apps_file.exists()
    desk = ft.build(fakes.fake_backends(), jpaths)
    desk.add("Figma", ft.window("Figma"), "com.figma.Desktop", 2)
    asked: list[str] = []

    class Asker:
        async def ask(self, app: str, label: str) -> AppPermission | None:
            asked.append(app)
            return AppPermission.BLOCKED

    w = Watcher(desk.windows, desk.store, EventBus(asyncio.get_running_loop()), Asker())
    try:
        await w.poll()
        await asyncio.sleep(0.05)
        assert asked == ["com.figma.Desktop"]
        assert 'com.figma.Desktop" = "blocked"' in jpaths.apps_file.read_text()
    finally:
        await w.stop()
        desk.glib.stop()


async def test_a_new_window_is_held_before_the_poll_sees_it(jpaths) -> None:
    """P4 race: the window opened after the last 2 s poll; the tool call itself holds it and asks."""
    from tests import fakes

    jpaths.apps_file.write_text('[apps]\n"org.gnome.Calculator" = "allowed"\n')
    desk = ft.build(fakes.fake_backends(), jpaths)
    desk.add("Calc", ft.window("Calc"), "org.gnome.Calculator", 1)
    asked: list[str] = []

    class Asker:
        async def ask(self, app: str, label: str) -> AppPermission | None:
            asked.append(app)
            return None  # dismissed: stays waiting

    w = Watcher(desk.windows, desk.store, EventBus(asyncio.get_running_loop()), Asker())
    try:
        await w.poll()
        desk.add("Figma", ft.window("Figma", ft.button("Share")), "com.figma.Desktop", 2)  # no poll since
        with pytest.raises(Exception, match="new app"):
            await desk.impl.window("Figma")
        await asyncio.sleep(0.05)
        assert asked == ["com.figma.Desktop"] and "com.figma.Desktop" in desk.windows.pending
        await w.poll()
        assert asked == ["com.figma.Desktop"]  # asked once
    finally:
        await w.stop()
        desk.glib.stop()


async def test_watcher_never_posts_a_private_window_title(jpaths) -> None:
    from tests import fakes

    jpaths.apps_file.write_text('[apps]\n"com.google.Chrome" = "allowed"\n')
    desk = ft.build(fakes.fake_backends(), jpaths)
    desk.add("Bank", ft.window("Bank - Google Chrome (Incognito)"), "com.google.Chrome", 1)
    bus = EventBus(asyncio.get_running_loop())
    titles: list[str] = []
    bus.subscribe(AppWindowOpened, lambda e: titles.append(e.title))
    bus.subscribe(ActiveWindowChanged, lambda e: titles.append(e.title))
    w = Watcher(desk.windows, desk.store, bus, None)  # type: ignore[arg-type]
    try:
        await w.poll()
        await bus.drain()
        assert titles and all(t == "" for t in titles)
    finally:
        desk.glib.stop()


class _NoTokens:
    async def load(self) -> str | None:
        return None

    async def save(self, token: str | None) -> None:
        pass


@pytest.mark.parametrize("fails", ["SelectDevices", "Start"])
async def test_a_failed_portal_start_closes_the_session(fails: str) -> None:
    """Refused, timed out or cancelled: the RemoteDesktop session never stays open."""
    bus = FakeBus()
    rd = portal.RemoteDesktop(bus, _NoTokens())  # type: ignore[arg-type]

    class Req:
        async def request(self, iface: str, member: str, sig: str, body: Any, **kw: Any) -> dict[str, Any]:
            if member == "CreateSession":
                return {"session_handle": "/session/7"}
            if member == fails:
                raise TimeoutError
            return {}

    rd.req = Req()  # type: ignore[assignment]
    with pytest.raises(TimeoutError):
        await rd._start()
    assert ("Close", []) in bus.calls


async def test_an_unanswered_portal_request_is_closed() -> None:
    """A dialog nobody answered is taken off the screen when the wait ends."""
    paths: list[tuple[str, str, str]] = []

    class Conn:
        unique_name = ":1.42"

        def add_message_handler(self, handler: Any) -> None:
            pass

        def remove_message_handler(self, handler: Any) -> None:
            pass

    class Bus:
        async def get(self) -> Conn:
            return Conn()

        async def call(self, dest: str, path: str, iface: str, member: str, *a: Any, **kw: Any) -> list[Any]:
            paths.append((path, iface, member))
            return []

    req = portal.Requester(Bus())  # type: ignore[arg-type]
    with pytest.raises(TimeoutError):
        await req.request(portal.RD, "Start", "", lambda t: [], timeout=0.01)
    closes = [(p, m) for p, i, m in paths if i == portal.REQUEST]
    assert len(closes) == 1 and closes[0][0].startswith("/org/freedesktop/portal/desktop/request/1_42/")


async def test_a_failed_window_listing_does_not_reopen_every_window(jpaths) -> None:
    """One hung app (LoopTimeout, Window Calls off) must not empty what the poll has seen."""
    from linux_jarvis.core.events import LoopTimeout
    from tests import fakes

    jpaths.apps_file.write_text('[apps]\n"org.gnome.Calculator" = "allowed"\n')
    desk = ft.build(fakes.fake_backends(), jpaths)
    desk.add("Calc", ft.window("Calc", ft.button("7")), "org.gnome.Calculator", 1)
    bus = EventBus(asyncio.get_running_loop())
    events: list[AppWindowOpened] = []
    bus.subscribe(AppWindowOpened, events.append)
    w = Watcher(desk.windows, desk.store, bus, None)  # type: ignore[arg-type]
    good = desk.windows._list_frames

    def hung(_resolver: Any) -> Any:
        raise LoopTimeout("an app did not answer")

    try:
        await w.poll()
        desk.windows._list_frames = hung
        await w.poll()
        desk.windows._list_frames = good
        await w.poll()
        await bus.drain()
    finally:
        await w.stop()
        desk.glib.stop()
    assert [e.title for e in events] == ["Calc"]
