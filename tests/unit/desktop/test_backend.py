"""DesktopImpl through the tools, on a fake tree (no desktop)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest

from linux_jarvis import tools
from linux_jarvis.core.events import EventBus
from linux_jarvis.desktop import backend as backend_mod
from linux_jarvis.desktop.image import Shot
from linux_jarvis.desktop.model import Element
from linux_jarvis.integrations.vault.api import Credentials
from linux_jarvis.policy.types import Category, Origin, RequestContext, StubPolicy
from linux_jarvis.tools import runtime
from tests import fakes
from tests.unit.desktop import fake_tree as ft


class Filter:
    def redact(self, text: str) -> str:
        return text.replace("S3cr3t!", "<secret>")


class FakeSession:
    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []

    async def click(self, x: float, y: float) -> None:
        self.calls.append(("click", x, y))

    async def combo(self, syms: list[int]) -> None:
        self.calls.append(("combo", tuple(syms)))

    async def scroll(self, x: float, y: float, steps: int) -> None:
        self.calls.append(("scroll", x, y, steps))

    async def drag(self, a: Any, b: Any) -> None:
        self.calls.append(("drag", a, b))


class FakePortal:
    def __init__(self) -> None:
        self.session_obj = FakeSession()
        self.opened = 0
        self.closed = 0
        self.bus = None

    @asynccontextmanager
    async def session(self, *, before: Any = None) -> AsyncIterator[FakeSession]:
        self.opened += 1
        try:
            yield self.session_obj
        finally:
            self.closed += 1


ALLOWED = (
    "firefox", "org.gnome.TextEditor", "org.example.App", "org.example.Game", "org.gnome.Ptyxis",
    "org.example.Chat", "org.gnome.Calculator", "org.example.Slow", "org.example.Shop", "com.microsoft.VSCode",
)  # fmt: skip


@pytest.fixture
def setup(jpaths, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[ft.Desk, fakes.Host]]:
    monkeypatch.setattr(backend_mod, "WAIT_MAX", 0.2)
    fakes.calls.clear()
    jpaths.apps_file.parent.mkdir(parents=True, exist_ok=True)
    jpaths.apps_file.write_text("[apps]\n" + "".join(f'"{app}" = "allowed"\n' for app in ALLOWED))
    backends = fakes.fake_backends()
    backends.register("secrets", Filter())
    portal = FakePortal()
    desk = ft.build(backends, jpaths, portal=portal)
    backends.register("desktop", desk.impl)
    host = fakes.Host(paths=jpaths, backends=backends, bus=EventBus(), policy=StubPolicy(allow=set(Category)))
    host.request = RequestContext(origin=Origin.CLI, turn_id=1)
    runtime.install(host)
    yield desk, host
    runtime.install(None)
    desk.glib.stop()


def form() -> tuple[ft.Node, ft.Node, ft.Node]:
    display = ft.field_("Nome", "")
    ok = ft.button("Salvar")
    saved = ft.Node(Element("alert", "Salvo!"), showing=False)
    ok.on_click = lambda: setattr(saved, "showing", True)
    pw = ft.field_("Senha", "S3cr3t!", password=True)
    root = ft.window("Cadastro", display, pw, ok, saved, ft.Node(Element("text", "", value="dica: S3cr3t!")))
    root.children[-1].el.value = "dica: S3cr3t!"
    return root, display, ok


async def test_look_numbers_hides_passwords_and_filters_secrets(setup) -> None:
    desk, _ = setup
    root, *_ = form()
    desk.add("Cadastro", root, "firefox", 10)
    res = await tools.call("look", {})
    assert res.ok
    lines = res.text.splitlines()
    assert lines[0] == "window: firefox | Cadastro | mail.google.com"  # site from the browser backend
    assert '[1] field "Nome" value=""' in lines
    assert '[2] field "Senha" value=<hidden>' in lines
    assert "S3cr3t!" not in res.text and "<secret>" in res.text
    pw_node = root.children[1]
    assert pw_node.reads == 0  # the password value was never fetched


async def test_act_fill_and_click_verify_and_return_the_new_list(setup) -> None:
    desk, _ = setup
    root, display, _ok = form()
    desk.add("Cadastro", root, "firefox", 10)
    await tools.call("look", {})
    res = await tools.call("act", {"steps": [{"fill": 1, "text": "Maria Ação €"}, {"click": 3}]})
    assert res.ok, res
    assert display.text == "Maria Ação €"
    assert '[0] ok: filled [1] “Nome” with "Maria Ação €" (checked)' in res.text
    assert "[1] ok: clicked [3] “Salvar” (click)" in res.text
    assert 'changed: [1] field "Nome" value="Maria Ação €"; 1 new: [4] alert "Salvo!"' in res.text
    assert "window: firefox | Cadastro" in res.text  # shape changed: the new list follows


async def test_fill_falls_back_to_paste_and_restores_the_clipboard(setup) -> None:
    desk, _ = setup
    field = ft.field_("Texto")
    field.editable_ok = False
    original = field.text

    def paste() -> bool:
        field.text = (desk.clipboard.content or b"").decode()
        return True

    desk.tree.paste_into = lambda node: paste()  # type: ignore[method-assign]
    desk.add("Doc", ft.window("Doc", field), "org.gnome.TextEditor", 11)
    await tools.call("look", {})
    res = await tools.call("act", {"steps": [{"fill": 1, "text": "çà ^~"}]})
    assert res.ok, res
    assert field.text == "çà ^~" != original and "(pasted, checked)" in res.text
    assert desk.clipboard.content == b"user's clipboard"  # restored


async def test_stops_at_the_first_failure(setup) -> None:
    desk, _ = setup
    root, display, _ok = form()
    desk.add("Cadastro", root, "firefox", 10)
    await tools.call("look", {})
    res = await tools.call("act", {"steps": [{"click": 99}, {"fill": 1, "text": "never"}]})
    assert not res.ok and "step 0 failed: there is no element [99]" in res.reason
    assert display.text == ""
    res = await tools.call("act", {"steps": [{"fill": 2, "text": "x"}]})
    assert not res.ok and "password or code field" in res.reason


async def test_mouse_fallback_uses_the_portal_only_for_the_action(setup) -> None:
    desk, _ = setup
    plain = ft.Node(Element("button", "Ícone"))  # no actions: needs the mouse
    desk.add("App", ft.window("App", plain), "org.example.App", 12)
    await tools.call("look", {})
    res = await tools.call("act", {"steps": [{"click": 1}]})
    assert not res.ok and "Window Calls is off" in res.reason  # no geometry without Window Calls
    desk.windows.wc = ft.FakeWC([ft.wc_win(7, 12, "App", "org.example.App", True, (100, 50, 400, 300))])
    desk.impl.actor.wc = desk.windows.wc  # type: ignore[assignment]
    await tools.call("look", {})
    res = await tools.call("act", {"steps": [{"click": 1}, {"keys": "ctrl+s"}]})
    assert res.ok, res
    portal = desk.impl.portal
    assert portal.session_obj.calls[0] == ("click", 100 + 10 + 10, 50 + 10 + 10)  # type: ignore[union-attr]
    assert portal.opened == portal.closed == 1  # type: ignore[union-attr]


async def test_at_clicks_by_position_on_the_last_image(setup) -> None:
    desk, _ = setup
    desk.add("Game", ft.window("Game"), "org.example.Game", 13)
    await tools.call("look", {})
    win = await desk.impl.window(None)
    desk.impl.shots[win.id] = Shot("/tmp/x.png", (200, 100, 640, 480))
    res = await tools.call("act", {"steps": [{"at": [10, 20]}]})
    assert res.ok, res
    assert desk.impl.portal.session_obj.calls == [("click", 210.0, 120.0)]  # type: ignore[union-attr]
    res = await tools.call("act", {"steps": [{"at": [9999, 1]}]})
    assert not res.ok and "outside the image" in res.reason


async def test_login_fills_directly_and_never_through_the_clipboard(setup) -> None:
    desk, host = setup
    user, pw = ft.field_("E-mail"), ft.field_("Senha", password=True)
    desk.add("Inbox - Gmail", ft.window("Inbox - Gmail", user, pw, ft.button("Entrar")), "firefox", 14)
    await tools.call("look", {})
    res = await tools.call("act", {"steps": [{"login": True}]})
    assert res.ok, res
    assert user.text == "ana" and pw.text == "secret"
    assert "[0] ok: login filled\n" in res.text and "secret" not in res.text and "ana" not in res.text
    assert desk.clipboard.history == []
    action = host.policy.calls[-1]
    assert action.category is Category.LOGIN and action.fields["Login"] == "Gmail work"


async def test_terminals_and_private_windows_are_refused(setup) -> None:
    desk, _ = setup
    desk.add("bash", ft.window("bash", ft.button("x")), "org.gnome.Ptyxis", 15)
    res = await tools.call("act", {"steps": [{"keys": "ctrl+c"}]})
    assert not res.ok and "terminal" in res.reason
    title = "Nova aba — Navegação privativa do Mozilla Firefox"
    desk.add(title, ft.window(title), "firefox", 16)
    res = await tools.call("look", {})
    assert not res.ok and "private" in res.reason


async def test_plan_act_categories_reach_policy(setup) -> None:
    desk, host = setup
    msg = ft.field_("Mensagem")
    msg.el.multiline = True
    desk.add("Chat", ft.window("Chat", msg, ft.button("Enviar")), "org.example.Chat", 17)
    await tools.call("look", {})
    host.policy = StubPolicy(allow={Category.EDIT})
    res = await tools.call("act", {"steps": [{"fill": 1, "text": "oi"}, {"click": 2}]})
    assert not res.ok  # Enviar = send_change, refused by the stub
    action = host.policy.calls[-1]
    assert action.category is Category.SEND_CHANGE
    assert action.fields["Mensagem"] == "oi" and action.fields["Click"] == "“Enviar”"
    assert msg.text == ""  # nothing ran


class FakeShot:
    def __init__(self, path: Path) -> None:
        self.path = path

    async def available(self) -> bool:
        return True

    async def capture(self) -> str:
        return str(self.path)


async def test_image_refusals(setup, tmp_path: Path) -> None:
    desk, _ = setup
    desk.impl.screenshot = FakeShot(tmp_path / "full.png")  # type: ignore[assignment]
    root, *_ = form()
    desk.add("Cadastro", root, "firefox", 10)
    desk.add("Banco", ft.window("Banco"), "org.bank.App", 20)
    desk.active = "Cadastro"
    wins = [
        ft.wc_win(1, 10, "Cadastro", "firefox", True, (0, 0, 800, 600)),
        ft.wc_win(2, 20, "Banco", "org.bank.App", False, (700, 500, 300, 300)),
    ]
    desk.windows.wc = ft.FakeWC(wins)  # type: ignore[assignment]
    res = await tools.call("look", {"image": True})
    assert not res.ok and "password field is open" in res.reason  # S3
    root.children[1].showing = False
    desk.store.path.write_text('[apps]\n"org.bank.App" = "blocked"\nfirefox = "allowed"\n')
    res = await tools.call("look", {"image": True})
    assert not res.ok and "overlaps this window and may not be seen" in res.reason


async def test_open_waits_for_the_window_and_returns_its_elements(setup, monkeypatch: pytest.MonkeyPatch) -> None:
    desk, _ = setup
    launched: list[tuple[str, ...]] = []

    async def fake_launch(spec: Any) -> int:
        launched.append(spec.argv)
        loop = asyncio.get_running_loop()
        calc = ft.window("Calculadora", *[ft.button(str(i)) for i in range(4)])
        loop.call_later(0.3, lambda: desk.add("Calculadora", calc, "org.gnome.Calculator", 30))
        return 30

    monkeypatch.setattr(backend_mod.launch, "launch", fake_launch)

    def fake_resolve(target: str, app: str | None) -> Any:
        from linux_jarvis.desktop.api import OpenTarget
        from linux_jarvis.desktop.launch import _spec

        resolved = OpenTarget("app", "org.gnome.Calculator", summary="Calculator")
        return _spec(resolved, ("gnome-calculator",), "Calc")

    monkeypatch.setattr(backend_mod.launch, "resolve", fake_resolve)
    res = await tools.call("open", {"target": "calculator"})
    assert res.ok, res
    assert launched == [("gnome-calculator",)]
    assert res.text.startswith("window: Calculator") and '[4] button "3"' in res.text


async def test_open_of_a_new_app_reads_nothing(setup, monkeypatch: pytest.MonkeyPatch, jpaths) -> None:
    desk, _ = setup
    jpaths.apps_file.write_text("[apps]\n")

    async def fake_launch(spec: Any) -> int:
        desk.add("Figma", ft.window("Figma", ft.button("Share")), "com.figma.Desktop", 31)
        return 31

    monkeypatch.setattr(backend_mod.launch, "launch", fake_launch)
    from linux_jarvis.desktop.api import OpenTarget
    from linux_jarvis.desktop.launch import _spec

    monkeypatch.setattr(
        backend_mod.launch,
        "resolve",
        lambda t, a: _spec(OpenTarget("app", "com.figma.Desktop", summary="Figma"), ("figma",), "Figma"),
    )
    res = await tools.call("open", {"target": "figma"})
    assert res.ok and "is new: nothing in it is read" in res.text and "Share" not in res.text
    assert "com.figma.Desktop" in desk.windows.pending


def test_credentials_repr_never_shows_the_password() -> None:
    assert "secret" not in repr(Credentials("ana", bytearray(b"secret")))


async def test_image_is_cropped_to_the_window_and_the_capture_removed(setup, tmp_path: Path) -> None:
    import gi  # type: ignore[import-not-found]

    gi.require_version("GdkPixbuf", "2.0")
    from gi.repository import GdkPixbuf  # type: ignore[import-not-found]

    desk, _ = setup
    full = tmp_path / "full.png"
    GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 1280, 800).savev(str(full), "png", [], [])
    desk.impl.screenshot = FakeShot(full)  # type: ignore[assignment]
    desk.add("Calc", ft.window("Calc", ft.button("7")), "org.gnome.Calculator", 40)
    desk.windows.wc = ft.FakeWC([ft.wc_win(3, 40, "Calc", "org.gnome.Calculator", True, (100, 50, 360, 600))])
    res = await tools.call("look", {"image": True})
    assert res.ok and res.image
    pix = GdkPixbuf.Pixbuf.new_from_file(res.image)
    assert (pix.get_width(), pix.get_height()) == (360, 600)
    assert not full.exists()  # the full-screen capture is never kept
    assert desk.impl.shots["3"].rect == (100, 50, 360, 600)


async def test_a_hung_app_returns_what_was_read(setup, monkeypatch: pytest.MonkeyPatch) -> None:
    """Plan 2642: 0.8 s per call, three tries, then what was read and "did not respond"."""
    import time as _time

    desk, _ = setup
    monkeypatch.setattr(backend_mod, "CHUNK_TIMEOUT", 0.05)
    desk.add("Slow", ft.window("Slow", ft.button("A")), "org.example.Slow", 50)

    class HungWalker(ft.FakeWalker):
        def step(self, seconds: float = 0.1) -> bool:
            _time.sleep(0.1)  # longer than the (patched) per-call limit
            return False

    desk.tree.Walker = lambda root, cap=900: HungWalker(root, cap)  # type: ignore[method-assign]
    res = await tools.call("look", {})
    assert (
        res.ok and '[1] button "A"' in res.text and "(the app did not respond; this list may be incomplete)" in res.text
    )


class MidQuestion(StubPolicy):
    """Allows EDIT, and runs ``during`` while the "question" is open (between plan_act and act)."""

    def __init__(self, during: Any) -> None:
        super().__init__(allow={Category.READ, Category.EDIT})
        self.during = during

    async def authorize(self, action: Any, ctx: Any) -> Any:
        if action.tool == "act":
            await self.during()
        return await super().authorize(action, ctx)


def shop() -> tuple[ft.Node, ft.Node, list[str]]:
    pressed: list[str] = []
    save, pay = ft.button("Salvar"), ft.button("Pagar agora")
    save.on_click = lambda: pressed.append("Salvar")
    pay.on_click = lambda: pressed.append("Pagar")
    return ft.window("Loja", save), pay, pressed


async def test_act_without_a_look_is_refused_before_policy(setup) -> None:
    desk, host = setup
    root, pay, pressed = shop()
    root.children = [pay]
    desk.add("Loja", root, "org.example.Shop", 60)
    res = await tools.call("act", {"steps": [{"click": 1}]})
    assert not res.ok and "no numbered list" in res.reason and "look" in res.next
    assert pressed == [] and host.policy.calls == []


async def test_act_runs_on_the_list_policy_approved_even_after_a_new_read(setup) -> None:
    """A read between plan_act and act (here a look while the question is open) puts
    "Pagar" at [1]; act still clicks the element policy approved ("Salvar", edit)."""
    desk, host = setup
    root, pay, pressed = shop()
    desk.add("Loja", root, "org.example.Shop", 60)
    await tools.call("look", {})

    async def reorder() -> None:
        root.children.insert(0, pay)
        win = await desk.impl.window(None)
        await desk.impl.look(win, find=None, image=False, cancel=runtime.require_request().cancel)

    host.policy = MidQuestion(reorder)
    res = await tools.call("act", {"steps": [{"click": 1}]})
    assert res.ok, res
    assert host.policy.calls[-1].category is Category.EDIT and pressed == ["Salvar"]


async def test_proactive_reads_keep_claudes_numbers(setup) -> None:
    desk, host = setup
    root, pay, _ = shop()
    desk.add("Loja", root, "org.example.Shop", 60)
    await tools.call("look", {})
    root.children.insert(0, pay)
    offer = RequestContext(origin=Origin.OFFER, proactive=True)
    win = await desk.impl.window(None)
    with runtime.using_request(offer):  # watch's look (policy allows it in balanced/auto)
        snap = await desk.impl.look(win, find=None, image=False, cancel=offer.cancel)
    assert '[1] button "Pagar agora"' in snap.text
    assert desk.impl.lists[win.id].elements[0].name == "Salvar"  # still Claude's list
    host.request = offer
    res = await tools.call("act", {"steps": [{"click": 1}]})
    assert not res.ok and "proactive look never acts" in res.reason


async def test_keys_are_checked_again_against_the_focus_when_they_run(setup) -> None:
    desk, host = setup
    search = ft.field_("Pesquisar")
    search.el.focused = True
    root, pay, pressed = shop()
    root.children = [search, pay]
    desk.add("Loja", root, "org.example.Shop", 60)
    await tools.call("look", {})

    async def focus_moves() -> None:
        search.el.focused, pay.el.focused = False, True

    host.policy = MidQuestion(focus_moves)
    res = await tools.call("act", {"steps": [{"keys": "Return"}]})
    assert host.policy.calls[-1].category is Category.EDIT  # Enter in a search box
    assert not res.ok and "counts as user_only, more than the user allowed (edit)" in res.reason
    assert pressed == [] and desk.impl.portal.session_obj.calls == []  # type: ignore[union-attr]


async def test_keys_never_type_into_a_focused_field(setup) -> None:
    desk, _ = setup
    name = ft.field_("Nome")
    name.el.focused = True
    desk.add("Form", ft.window("Form", name), "org.example.App", 61)
    await tools.call("look", {})
    res = await tools.call("act", {"steps": [{"keys": "c"}]})
    assert not res.ok and "use fill for text" in res.reason
    res = await tools.call("act", {"steps": [{"keys": "1 2 3 4 5 6"}]})
    assert not res.ok and "types text" in res.reason
    res = await tools.call("act", {"steps": [{"keys": "alt+F2"}]})
    assert not res.ok and "GNOME Shell shortcut" in res.reason


async def test_portal_input_only_goes_to_the_window_in_front(setup) -> None:
    desk, _ = setup
    desk.add("Editor", ft.window("Editor", ft.button("A")), "org.example.App", 62)
    await tools.call("look", {"window": "Editor"})
    desk.add("bash", ft.window("bash"), "org.gnome.Ptyxis", 63)  # the terminal takes the focus
    res = await tools.call("act", {"window": "Editor", "steps": [{"keys": "ctrl+s"}]})
    assert not res.ok and "is not the window in front" in res.reason
    assert desk.impl.portal.session_obj.calls == []  # type: ignore[union-attr]


async def test_terminal_panes_inside_other_apps_are_refused(setup) -> None:
    desk, _ = setup
    pane = ft.Node(Element("panel", "Terminal 1, bash"), [ft.field_("Terminal input")])
    term = ft.Node(Element("terminal", "", raw_role="terminal", actions=("click",)))
    editor = ft.field_("main.py")
    desk.add("main.py - Code", ft.window("main.py - Code", editor, pane, term), "com.microsoft.VSCode", 64)
    res = await tools.call("look", {})
    assert '[3] field "Terminal input"' in res.text, res.text
    for step in ({"fill": 3, "text": "rm -rf ~"}, {"click": 4}, {"click": 3}):
        res = await tools.call("act", {"steps": [step]})
        assert not res.ok and "terminal" in res.reason, step
    res = await tools.call("act", {"steps": [{"fill": 1, "text": "print('ok')"}]})
    assert res.ok, res


async def test_a_failed_step_after_the_window_changed_returns_the_new_list(setup) -> None:
    desk, _ = setup
    root, *_ = form()
    desk.add("Cadastro", root, "firefox", 10)
    await tools.call("look", {})
    res = await tools.call("act", {"steps": [{"click": 3}, {"click": 99}]})
    assert not res.ok and "step 1 failed" in res.reason
    assert res.text.startswith("window: firefox | Cadastro") and '[4] alert "Salvo!"' in res.text
    lines = res.to_text().splitlines()  # what Claude reads: reason and next in one line each, then the list
    assert lines[0] == "ok: false" and lines[1].startswith("reason: step 1 failed")
    assert lines[2].startswith("next: The window changed")
    assert lines[3] == "window: firefox | Cadastro | mail.google.com"


def test_open_follows_only_web_and_mailto_links() -> None:
    from linux_jarvis import errors
    from linux_jarvis.desktop import launch

    for target in ("vscode://file/tmp/x", "steam://run/1", "apt://hello", "tg://resolve?domain=x", "tel:+5511"):
        with pytest.raises(errors.JarvisError) as exc:
            launch.resolve(target, None)
        assert exc.value.code in ("scheme", "no_app"), target
    with pytest.raises(errors.JarvisError, match="does not follow vscode"):
        launch.resolve("vscode://file/tmp/x", "firefox")


async def test_a_single_key_needs_a_known_focus(setup) -> None:
    desk, _ = setup
    desk.add("Mail", ft.window("Mail", ft.button("Arquivar")), "org.example.App", 65)
    await tools.call("look", {})
    res = await tools.call("act", {"steps": [{"keys": "c"}]})
    assert not res.ok and "could type text" in res.reason


async def test_an_app_without_a_tree_is_pictured_and_clicked_by_position(setup, tmp_path: Path) -> None:
    """C4: a window with no accessibility frame takes look image=true, then act at."""
    import gi  # type: ignore[import-not-found]

    gi.require_version("GdkPixbuf", "2.0")
    from gi.repository import GdkPixbuf  # type: ignore[import-not-found]

    desk, _ = setup
    full = tmp_path / "full.png"
    GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 1280, 800).savev(str(full), "png", [], [])
    desk.impl.screenshot = FakeShot(full)  # type: ignore[assignment]
    game = ft.wc_win(5, 90, "Game", "org.example.Game", True, (200, 100, 640, 480))
    desk.windows.wc = ft.FakeWC([game])  # type: ignore[assignment]  # no frame: pid 90 is not in the tree
    res = await tools.call("look", {})
    assert not res.ok and "image=true" in res.next
    res = await tools.call("look", {"image": True})
    assert res.ok and res.image, res
    assert "no accessibility tree" in res.text
    res = await tools.call("act", {"steps": [{"at": [10, 20]}]})
    assert res.ok, res
    assert desk.impl.portal.session_obj.calls == [("click", 210.0, 120.0)]  # type: ignore[union-attr]


async def test_no_picture_of_a_browser_or_password_manager_without_a_tree(setup, tmp_path: Path) -> None:
    """S3: without a tree no password field can be seen, so these apps are never pictured."""
    desk, _ = setup
    desk.impl.screenshot = FakeShot(tmp_path / "full.png")  # type: ignore[assignment]
    browser = ft.wc_win(6, 91, "Entrar", "firefox", True, (0, 0, 800, 600))
    desk.windows.wc = ft.FakeWC([browser])  # type: ignore[assignment]
    res = await tools.call("look", {"image": True})
    assert not res.ok and "no picture is taken of a browser" in res.reason
    desk.store.path.write_text('[apps]\n"org.example.Game" = "allowed"\n"com.bitwarden.desktop" = "allowed"\n')
    wins = [
        ft.wc_win(5, 90, "Game", "org.example.Game", True, (200, 100, 640, 480)),
        ft.wc_win(7, 92, "Bitwarden", "com.bitwarden.desktop", False, (300, 200, 400, 400)),
    ]
    desk.windows.wc = ft.FakeWC(wins)  # type: ignore[assignment]
    res = await tools.call("look", {"image": True})
    assert not res.ok and "password field in it could not be seen" in res.reason
