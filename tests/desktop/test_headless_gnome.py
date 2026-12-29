"""The desktop backend against real apps in the isolated headless GNOME (never the live one).

Run inside the recipe of docs/dev/libraries-desktop-audio.md section 15 (with the empty
private system bus), for example:

    /tmp/desktop-lab/run.sh .venv/bin/python -m pytest -m desktop tests/desktop -s

Every test skips unless WAYLAND_DISPLAY is the isolated one (``jarvis-test-0``).
"""

from __future__ import annotations

import asyncio
import os
import shutil
import statistics
import time
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from linux_jarvis import tools
from linux_jarvis.core.events import AppWindowOpened, EventBus, GLibLoop
from linux_jarvis.desktop import atspi
from linux_jarvis.desktop.apps import AppStore
from linux_jarvis.desktop.backend import DesktopImpl
from linux_jarvis.desktop.bus import SessionBus
from linux_jarvis.desktop.portal import RemoteDesktop, Screenshot
from linux_jarvis.desktop.windows import Watcher, Windows
from linux_jarvis.policy.types import AppPermission, Category, Origin, RequestContext, StubPolicy
from linux_jarvis.tools import runtime
from tests import fakes

pytestmark = [
    pytest.mark.desktop,
    pytest.mark.skipif(
        os.environ.get("WAYLAND_DISPLAY") != "jarvis-test-0", reason="needs the isolated headless GNOME"
    ),
]


class NoSecrets:
    def redact(self, text: str) -> str:
        return text.replace("hunter2", "<secret>")


class ScriptedAsker:
    def __init__(self, answer: AppPermission) -> None:
        self.answer = answer
        self.asked: list[str] = []

    async def ask(self, app: str, label: str) -> AppPermission | None:
        self.asked.append(app)
        return self.answer


@pytest.fixture
async def desk(jpaths) -> AsyncIterator[tuple[DesktopImpl, fakes.Host, Windows]]:
    glib = GLibLoop().start()
    await glib.run(atspi.init, timeout=3.0)
    bus = SessionBus()
    backends = fakes.fake_backends()
    backends.register("secrets", NoSecrets())
    jpaths.apps_file.parent.mkdir(parents=True, exist_ok=True)
    jpaths.apps_file.write_text(
        "[apps]\n"
        + "".join(f'"{a}" = "allowed"\n' for a in ("org.gnome.Calculator", "org.gnome.TextEditor"))
        + "".join(f'"{a}" = "allowed"\n' for a in ("org.gnome.Ptyxis", "google-chrome"))
        + "".join(f'"{a}" = "allowed"\n' for a in ("org.example.Pw", "org.example.Shop"))  # GTK 4 ids, no .desktop
    )
    store = AppStore(jpaths.apps_file)
    windows = Windows(glib, bus, store=store)
    impl = DesktopImpl(
        glib=glib,
        backends=backends,
        windows=windows,
        store=store,
        outputs_dir=jpaths.outputs_dir,
        portal=RemoteDesktop(bus, tokens=_Tokens()),
        screenshot=Screenshot(bus),
    )
    backends.register("desktop", impl)
    host = fakes.Host(paths=jpaths, backends=backends, bus=EventBus(), policy=StubPolicy(allow=set(Category)))
    host.bus.bind(asyncio.get_running_loop())
    host.request = RequestContext(origin=Origin.CLI, turn_id=1)
    runtime.install(host)
    yield impl, host, windows
    runtime.install(None)
    bus.close()
    glib.stop()


class _Tokens:
    async def load(self) -> str | None:
        return None

    async def save(self, token: str | None) -> None:
        return None


async def _open(name: str) -> str:
    res = await tools.call("open", {"target": name})
    assert res.ok, res
    return res.text


async def _timed_looks(impl: DesktopImpl, ref: str, n: int = 10) -> list[float]:
    out = []
    for _ in range(n):
        win = await impl.window(ref)
        t = time.perf_counter()
        await impl.look(win, find=None, image=False, cancel=runtime.require_request().cancel)
        out.append(time.perf_counter() - t)
    return out


async def test_calculator_read_click_and_verify(desk) -> None:
    impl, _host, _w = desk
    text = await _open("calculator")
    print("\n--- open calculator ->\n" + text)
    assert "button" in text and '"7"' in text
    look = await tools.call("look", {"window": "Calcul"})
    lines = {ln.split("] ", 1)[1]: ln.split("]")[0][1:] for ln in look.text.splitlines() if ln.startswith("[")}
    num = {k.split('"')[1]: int(v) for k, v in lines.items() if k.startswith("button ")}
    steps = [{"click": num["7"]}, {"click": num["+"]}, {"click": num["2"]}, {"click": num["="]}]
    t = time.perf_counter()
    res = await tools.call("act", {"steps": steps, "window": "Calcul"})
    print(f"--- act 7 + 2 = ({time.perf_counter() - t:.2f} s with the change wait) ->\n{res.to_text()}")
    assert res.ok, res
    assert "9" in res.text.split("changed:", 1)[1]
    times = await _timed_looks(impl, "Calcul")
    print(f"--- calculator read: median {statistics.median(times) * 1000:.0f} ms, max {max(times) * 1000:.0f} ms")


async def test_text_editor_fill_accents(desk) -> None:
    impl, _host, _w = desk
    text = await _open("text editor")
    print("\n--- open text editor ->\n" + text)
    look = await tools.call("look", {"window": "Editor", "find": "field"})
    print("--- look find=field ->\n" + look.text)
    field = int(look.text.splitlines()[1].split("]")[0][1:])
    phrase = "Olá, ação: ç Ç € ^~ «aspas» — fim"
    t = time.perf_counter()
    res = await tools.call("act", {"steps": [{"fill": field, "text": phrase}], "window": "Editor"})
    print(f"--- act fill ({time.perf_counter() - t:.3f} s) ->\n{res.to_text()}")
    assert res.ok, res
    again = await tools.call("look", {"window": "Editor", "find": "Olá"})
    print("--- look again ->\n" + again.text)
    assert phrase in again.text
    times = await _timed_looks(impl, "Editor")
    print(f"--- editor read: median {statistics.median(times) * 1000:.0f} ms, max {max(times) * 1000:.0f} ms")
    typed = await tools.call("act", {"steps": [{"keys": "c"}], "window": "Editor"})
    print("--- a single-key shortcut while the text view has the focus ->\n" + typed.to_text())
    assert not typed.ok and "use fill for text" in typed.reason
    shell = await tools.call("act", {"steps": [{"keys": "alt+F2"}], "window": "Editor"})
    print("--- a GNOME Shell shortcut ->\n" + shell.to_text())
    assert not shell.ok and "GNOME Shell shortcut" in shell.reason
    keys = await tools.call("act", {"steps": [{"keys": "ctrl+a"}], "window": "Editor"})
    print("--- keys without a portal ->\n" + keys.to_text())
    assert not keys.ok
    text_keys = await tools.call("act", {"steps": [{"keys": "hello"}], "window": "Editor"})
    print("--- text as keys ->\n" + text_keys.to_text())
    assert not text_keys.ok and "shortcut" in text_keys.reason
    img = await tools.call("look", {"window": "Editor", "image": True})
    print("--- image without Window Calls ->\n" + img.to_text())
    assert not img.ok


async def test_password_value_never_read(desk, tmp_path: Path) -> None:
    """A GTK 4 password entry: its value is not in the list (S3)."""
    script = tmp_path / "pw.py"
    script.write_text(
        "import gi\ngi.require_version('Gtk','4.0')\nfrom gi.repository import Gtk\n"
        "app=Gtk.Application(application_id='org.example.Pw')\n"
        "def on(a):\n w=Gtk.ApplicationWindow(application=a,title='Sign in')\n b=Gtk.Box(orientation=1)\n"
        " u=Gtk.Entry(); u.set_text('ana'); b.append(u)\n p=Gtk.PasswordEntry(); p.set_text('hunter2'); b.append(p)\n"
        " b.append(Gtk.Label(label='code hunter2')); w.set_child(b); w.present()\n"
        "app.connect('activate',on); app.run([])\n"
    )
    proc = await asyncio.create_subprocess_exec("/usr/bin/python3", str(script))
    try:
        _impl, _host, windows = desk
        for _ in range(60):
            if any(w.info.title == "Sign in" for w in await windows.list()):
                break
            await asyncio.sleep(0.25)
        look = await tools.call("look", {"window": "Sign in"})
        print("\n--- look at a sign-in window ->\n" + look.text)
        assert look.ok and "value=<hidden>" in look.text and "hunter2" not in look.text
        assert "<secret>" in look.text  # the vault filter ran over the text
        res = await tools.call("act", {"steps": [{"login": True}], "window": "Sign in"})
        print("--- login (no saved login for this app) ->\n" + res.to_text())
    finally:
        proc.terminate()
        await proc.wait()


async def test_new_app_is_asked_once_and_not_read_before(desk, jpaths) -> None:
    _impl, host, windows = desk
    jpaths.apps_file.write_text('mode = "balanced"\n\n[apps]\n"org.gnome.Calculator" = "allowed"\n')
    await _open("calculator")
    proc = await asyncio.create_subprocess_exec("gnome-text-editor", "--new-window")
    try:
        asker = ScriptedAsker(AppPermission.ON_REQUEST)
        opened: list[AppWindowOpened] = []
        host.bus.subscribe(AppWindowOpened, opened.append)
        watcher = Watcher(windows, AppStore(jpaths.apps_file), host.bus, asker)
        asker_answer = asyncio.Event()

        async def slow_ask(app: str, label: str) -> AppPermission | None:
            asker.asked.append(app)
            await asker_answer.wait()
            return asker.answer

        asker.ask = slow_ask  # type: ignore[method-assign]
        for _ in range(40):
            await watcher.poll()
            if "org.gnome.TextEditor" in windows.pending:
                break
            await asyncio.sleep(0.25)
        await host.bus.drain()
        print("\n--- events:", [(e.app, e.is_new) for e in opened])
        assert any(e.app == "org.gnome.TextEditor" and e.is_new for e in opened)
        blocked = await tools.call("look", {"window": "Editor"})
        print("--- look before the answer ->\n" + blocked.to_text())
        assert not blocked.ok and "new app" in blocked.reason
        asker_answer.set()
        await asyncio.sleep(0.2)
        print("--- apps.toml after the answer ->\n" + jpaths.apps_file.read_text())
        assert '"org.gnome.TextEditor" = "on_request"' in jpaths.apps_file.read_text()
        assert (await tools.call("look", {"window": "Editor"})).ok
        proc2 = await asyncio.create_subprocess_exec("gnome-text-editor", "--new-window")
        for _ in range(12):
            await watcher.poll()
            await asyncio.sleep(0.25)
        if proc2.returncode is None:  # a second --new-window usually hands over and exits
            proc2.terminate()
        await proc2.wait()
        print("--- asked:", asker.asked)
        assert asker.asked == ["org.gnome.TextEditor"]
    finally:
        if proc.returncode is None:
            proc.terminate()
        await proc.wait()


async def test_terminal_windows_refuse_act(desk) -> None:
    if shutil.which("ptyxis") is None:
        pytest.skip("no ptyxis here (Ubuntu 24.04 ships gnome-terminal)")
    proc = await asyncio.create_subprocess_exec("ptyxis", "--new-window")
    try:
        _impl, _host, windows = desk
        term = None
        for _ in range(60):
            term = next((w for w in await windows.list() if w.info.terminal), None)
            if term:
                break
            await asyncio.sleep(0.25)
        if term is None:
            pytest.skip("ptyxis did not show a window here")
        res = await tools.call("act", {"steps": [{"keys": "ctrl+c"}], "window": term.info.id})
        print("\n--- act in a terminal ->\n" + res.to_text())
        assert not res.ok and "terminal" in res.reason
    finally:
        proc.terminate()
        await proc.wait()


FORM = """<!doctype html><html lang="pt"><head><meta charset="utf-8"><title>Cadastro</title></head><body>
<h1>Cadastro</h1>
<label>Nome <input id="nome" name="nome"></label>
<label>Senha <input id="senha" type="password" value="hunter2"></label>
<label><input type="checkbox" id="termos"> Aceito os termos</label>
<button onclick="document.title='Salvo: '+document.getElementById('nome').value">Salvar</button>
</body></html>"""


async def test_chrome_page_read_and_click(desk, tmp_path: Path) -> None:
    """Chrome with a temporary profile (XDG_CONFIG_HOME is the isolated one), a local page."""
    import shutil

    if shutil.which("google-chrome-stable") is None:
        pytest.skip("Google Chrome is not installed")
    config = Path(os.environ.get("XDG_CONFIG_HOME", ""))
    assert config.is_relative_to("/tmp"), "only with the isolated config dir"
    (config / "google-chrome").mkdir(parents=True, exist_ok=True)
    (config / "google-chrome" / "First Run").touch()  # no first-run dialog in the temp profile
    page = tmp_path / "form.html"
    page.write_text(FORM, encoding="utf-8")
    res = await tools.call("open", {"target": str(page), "app": "chrome"})
    print("\n--- open the page in Chrome ->\n" + res.to_text())
    assert res.ok, res
    look = await tools.call("look", {"window": "Cadastro"})
    for _ in range(40):  # Chrome builds the page tree a moment after the window
        look = await tools.call("look", {"window": "Cadastro"})
        if look.ok and "Salvar" in look.text:
            break
        await asyncio.sleep(0.25)
    print("--- look ->\n" + look.text)
    assert "hunter2" not in look.text and "value=<hidden>" in look.text
    nums = {
        ln.split('"')[1]: int(ln.split("]")[0][1:]) for ln in look.text.splitlines() if ln.startswith("[") and '"' in ln
    }
    name = next(v for k, v in nums.items() if k.startswith("Nome"))
    steps = [{"click": nums["Aceito os termos"]}, {"click": nums["Salvar"]}]
    t = time.perf_counter()
    act = await tools.call("act", {"steps": steps, "window": "Cadastro"})
    print(f"--- act: click the checkbox and Salvar ({time.perf_counter() - t:.2f} s) ->\n{act.to_text()}")
    assert act.ok, act
    assert 'checkbox "Aceito os termos" on' in act.text and "Salvo: " in act.text
    # Chrome's page fields have no EditableText: filling needs focus + paste, which needs the
    # clipboard and the portal's keyboard; this headless session has neither.
    fill = await tools.call("act", {"steps": [{"fill": name, "text": "Maria Ação"}], "window": "Salvo"})
    print("--- fill in Chrome without clipboard/portal ->\n" + fill.to_text())
    assert not fill.ok and "clipboard" in fill.reason


SHOP = (
    "import gi\ngi.require_version('Gtk','4.0')\nfrom gi.repository import Gtk\n"
    "app=Gtk.Application(application_id='org.example.Shop')\n"
    "def on(a):\n w=Gtk.ApplicationWindow(application=a,title='Loja')\n b=Gtk.Box(orientation=1)\n"
    " e=Gtk.Entry(); e.update_property([Gtk.AccessibleProperty.LABEL],['Pesquisar']); b.append(e)\n"
    " s=Gtk.Button(label='Salvar'); s.connect('clicked',lambda *_: w.set_title('salvou')); b.append(s)\n"
    " p=Gtk.Button(label='Pagar agora'); p.connect('clicked',lambda *_: w.set_title('PAGOU')); b.append(p)\n"
    " w.set_child(b); w.present(); e.grab_focus()\n"
    "app.connect('activate',on); app.run([])\n"
)


async def test_act_keeps_to_what_policy_approved(desk, tmp_path: Path) -> None:
    """Real GTK 4 app: act needs a look first, and "Pagar" is user_only. (Moving the focus
    while a question is open cannot be shown here: headless windows never get the focus,
    grab_focus returns False; that part is a unit test.)"""
    _impl, host, windows = desk
    script = tmp_path / "shop.py"
    script.write_text(SHOP)
    proc = await asyncio.create_subprocess_exec("/usr/bin/python3", str(script))
    try:
        for _ in range(60):
            if any(w.info.title == "Loja" for w in await windows.list()):
                break
            await asyncio.sleep(0.25)
        first = await tools.call("act", {"steps": [{"click": 2}], "window": "Loja"})
        print("\n--- act before any look ->\n" + first.to_text())
        assert not first.ok and "no numbered list" in first.reason
        look = await tools.call("look", {"window": "Loja"})
        print("--- look ->\n" + look.text)
        nums = {ln.split('"')[1]: int(ln.split("]")[0][1:]) for ln in look.text.splitlines() if ln.startswith("[")}
        pay = nums["Pagar agora"]
        host.policy = StubPolicy(allow={Category.READ, Category.EDIT})
        res = await tools.call("act", {"steps": [{"click": pay}], "window": "Loja"})
        print(f"--- click Pagar (policy allows read+edit only), category {host.policy.calls[-1].category.value} ->")
        print(res.to_text())
        assert host.policy.calls[-1].category is Category.USER_ONLY and not res.ok

        assert all(w.info.title != "PAGOU" for w in await windows.list())
    finally:
        proc.terminate()
        await proc.wait()


SIGNUP = (
    "import gi, sys\ngi.require_version('Gtk','4.0')\nfrom gi.repository import Gtk, GLib\n"
    "app=Gtk.Application(application_id='org.example.Signup')\n"
    "def on(a):\n w=Gtk.ApplicationWindow(application=a,title='Sign up')\n b=Gtk.Box(orientation=1)\n"
    " u=Gtk.Entry(); u.set_text('ana'); b.append(u)\n"
    " p1=Gtk.PasswordEntry(); b.append(p1)\n p2=Gtk.PasswordEntry(); b.append(p2)\n"
    " b.append(Gtk.Button(label='Create account')); w.set_child(b); w.present()\n"
    " def tell():\n"  # the check reads the fields itself: equal, and how long (never the text)
    "  open(sys.argv[1],'w').write(f'{p1.get_text()==p2.get_text()} {len(p1.get_text())}'); return True\n"
    " GLib.timeout_add(200, tell)\n"
    "app.connect('activate',on); app.run([sys.argv[0]])\n"
)


async def test_generated_password_goes_into_the_real_password_fields(desk, tmp_path: Path) -> None:
    """S2 generate on a real GTK 4 form: both password entries get the new password, the
    answer never shows it. The vault is a stand-in (rbw is not installed here)."""
    from linux_jarvis.integrations.vault.api import Credentials
    from linux_jarvis.integrations.vault.backend import RbwVault

    class Vault(RbwVault):
        def __init__(self) -> None:
            self.creds: Credentials | None = None

        async def find_login(self, url: str):  # type: ignore[override]
            return None

        async def generate_password(self, *, length: int = 24, save=None) -> Credentials:  # type: ignore[override]
            self.creds = Credentials("", bytearray(b"Gen-3r4t3d-pw!"))
            return self.creds

    class Tab:
        async def current_url(self, window):  # type: ignore[no-untyped-def]
            return "https://accounts.example.com/signup"

    _impl, host, windows = desk
    vault = Vault()
    host.backends.register("vault", vault)
    host.backends.register("browser", Tab())
    host.backends.secrets.redact = lambda text: text  # type: ignore[method-assign]
    script, state = tmp_path / "signup.py", tmp_path / "state.txt"
    script.write_text(SIGNUP)
    proc = await asyncio.create_subprocess_exec("/usr/bin/python3", str(script), str(state))
    try:
        for _ in range(60):
            if any(w.info.title == "Sign up" for w in await windows.list()):
                break
            await asyncio.sleep(0.25)
        for win in await windows.list():  # allow this app (its id comes from the tree)
            if win.info.title == "Sign up":
                host.paths.apps_file.write_text(host.paths.apps_file.read_text() + f'"{win.info.app}" = "allowed"\n')
        look = await tools.call("look", {"window": "Sign up"})
        print("\n--- look at a sign-up form ->\n" + look.to_text())
        res = await tools.call("act", {"steps": [{"password": "generate"}], "window": "Sign up"})
        print("--- act password=generate ->\n" + res.to_text())
        action = host.policy.calls[-1]
        print(f"--- question: category {action.category.value}, site {action.site}, fields {dict(action.fields)}")
        await asyncio.sleep(0.5)
        print("--- the app's own check (equal, length) -> " + state.read_text())
        assert res.ok and "new password filled and saved in the vault" in res.text
        assert "Gen-3r4t3d" not in res.to_text()
        assert state.read_text() == "True 14"
        assert vault.creds is not None and vault.creds.password == bytearray()
    finally:
        proc.terminate()
        await proc.wait()


async def test_a_real_error_dialog_becomes_a_screen_error(desk, jpaths, tmp_path: Path) -> None:
    """A real error dialog (zenity) becomes ScreenError with its window id, and look reads
    exactly that window. (Typing needs a focused field, which headless windows never get:
    the text-changed event arrives with EDITABLE but not FOCUSED, so it is a unit test.)"""
    from linux_jarvis.core.events import ScreenError

    impl, host, windows = desk
    impl.bus = host.bus
    errors_seen: list[ScreenError] = []
    host.bus.subscribe(ScreenError, errors_seen.append)
    watcher = Watcher(windows, impl.store, host.bus, ScriptedAsker(AppPermission.ALLOWED), redact=NoSecrets().redact)
    loop = asyncio.get_running_loop()

    def alert(seen: atspi.AlertSeen) -> None:
        loop.call_soon_threadsafe(lambda: loop.create_task(watcher.alert(seen)))

    tap = atspi.EventTap(impl.user_typed, alert)
    await impl.glib.run(tap.start, timeout=3.0)
    jpaths.apps_file.write_text(jpaths.apps_file.read_text() + '"org.gnome.Zenity" = "allowed"\n')
    proc = await asyncio.create_subprocess_exec(
        "zenity", "--warning", "--title", "Sync", "--text", "Erro: disco cheio (hunter2)"
    )
    try:
        t = time.perf_counter()
        for _ in range(60):
            await watcher.poll()  # the 2 s poll, run faster here
            await host.bus.drain()
            if errors_seen:
                break
            await asyncio.sleep(0.25)
        print(f"\n--- ScreenError after {time.perf_counter() - t:.1f} s of polling:")
        for e in errors_seen:
            print(f"--- ScreenError(app={e.app!r}, title={e.title!r}, window_id={e.window_id!r}, text={e.text!r})")
        assert errors_seen and errors_seen[0].window_id and "disco cheio" in errors_seen[0].text
        assert errors_seen[0].app == "org.gnome.Zenity" and "hunter2" not in errors_seen[0].text
        look = await tools.call("look", {"window": errors_seen[0].window_id})
        print("--- look(window=<that id>) ->\n" + look.text)
        assert look.ok and "disco cheio" in look.text
    finally:
        await impl.glib.run(tap.stop, timeout=1.0)
        proc.terminate()
        await proc.wait()
