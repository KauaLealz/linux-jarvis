from __future__ import annotations

import asyncio
import logging
import sys
from pathlib import Path

import pytest

from linux_jarvis import errors, paths
from linux_jarvis.core.events import EventBus
from linux_jarvis.integrations.vault.api import LoginCandidate, VaultBackend
from linux_jarvis.integrations.vault.backend import RbwVault, SaveTarget, match_entry, normalized_host, site_target
from linux_jarvis.integrations.vault.clipboard import MAX_PASTE, Clipboard
from linux_jarvis.integrations.vault.filter import VaultSecretFilter
from linux_jarvis.integrations.vault.rbw import Entry, Rbw
from linux_jarvis.integrations.vault.service import VaultService
from linux_jarvis.policy.types import Category, Origin, RequestContext, StubPolicy
from linux_jarvis.tools import runtime
from linux_jarvis.tools.backends import Backends
from tests import fakes

from .conftest import PASSWORD, FakeEnv


def make(fake: FakeEnv, clear_after: float = 30.0) -> RbwVault:
    return RbwVault(Rbw(env=fake.env), VaultSecretFilter(), Clipboard(env=fake.env, clear_after=clear_after))


def test_normalized_host() -> None:
    assert normalized_host("https://Mail.Google.com./mail/u/0/") == "mail.google.com"
    assert normalized_host("mail.google.com/mail/u/0/#inbox") == "mail.google.com"
    assert normalized_host("https://bücher.de/") == "xn--bcher-kva.de"
    assert normalized_host("about:blank") is None
    assert normalized_host("localhost:8080/x") == "localhost"
    assert normalized_host("") is None


def test_match_is_exact_host_only() -> None:
    entries = [Entry("1", "Google", "a", ("https://google.com",)), Entry("2", "Mail", "a", ("mail.google.com",))]
    assert match_entry("https://mail.google.com/x", entries)[0].id == "2"  # type: ignore[index]
    assert match_entry("https://google.com/", entries)[0].id == "1"  # type: ignore[index]
    for url in (
        "https://accounts.google.com/",  # subdomain of an item's host
        "https://mail.google.com.evil.io/",  # look-alike suffix
        "https://evil.io/?u=https://mail.google.com",  # the item host in the query
        "https://google.co/",
        "file:///home/ana/mail.google.com",
        "",
    ):
        assert match_entry(url, entries) is None, url
    assert match_entry("http://google.com/", [Entry("1", "G", "a", ("https://google.com",))]) is None


def test_tab_without_scheme_or_with_hidden_www_is_refused() -> None:
    https_item = [Entry("1", "Ex", "a", ("https://example.com/",))]
    # Chrome's bar text ("example.com/login") hides http vs https: never matched.
    assert match_entry("example.com/login", https_item) is None
    assert match_entry("https://example.com/login", https_item) is not None
    # The real Chrome tab on www.example.com does not get the example.com item...
    assert match_entry("https://www.example.com/login", https_item) is None
    # ...and gets the item saved for www.example.com.
    www_item = [Entry("2", "Ex www", "a", ("https://www.example.com/login",))]
    assert match_entry("https://www.example.com/", www_item) is not None


async def test_find_login_and_credentials(fake: FakeEnv, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    vault = make(fake)
    assert isinstance(vault, VaultBackend)
    assert await vault.find_login("mail.google.com/mail/u/0/#inbox") is None  # no scheme: refused
    cand = await vault.find_login("https://mail.google.com/mail/u/0/#inbox")
    assert cand == LoginCandidate("mail.google.com", "Gmail - work", "id-gmail")
    assert cand is not None
    creds = await vault.credentials(cand)
    assert isinstance(creds.password, bytearray)
    assert creds.username == "ana@example.com"
    assert bytes(creds.password) == PASSWORD.encode()
    assert PASSWORD not in repr(creds)
    buf = creds.password
    creds.wipe()
    assert set(buf) == {0} and creds.password == bytearray()
    # the filter now knows it
    assert PASSWORD not in vault.secrets.redact(f"the field shows {PASSWORD}")
    # never on a command line, never in a log
    assert PASSWORD not in fake.argv_log()
    assert PASSWORD not in caplog.text


async def test_domain_mismatch_refused(fake: FakeEnv) -> None:
    vault = make(fake)
    assert await vault.find_login("https://accounts.google.com/signin") is None
    assert await vault.find_login("https://login.bank.example.com.br/") is None
    assert await vault.find_login("about:newtab") is None


async def test_locked_vault_and_cancelled_pinentry(fake: FakeEnv) -> None:
    db = fake.db()
    db["unlocked"] = False
    fake.write_db(db)
    vault = make(fake)
    assert await vault.unlocked() is False
    with pytest.raises(errors.JarvisError) as exc:
        await vault.find_login("https://mail.google.com/")
    assert exc.value.code == "vault_locked"
    assert "master password" in exc.value.fix
    fake.env["FAKE_RBW_PINENTRY"] = "ok"  # the user typed it in rbw's window
    vault = make(fake)
    assert await vault.find_login("https://mail.google.com/") is not None
    assert await vault.unlocked() is True


async def test_rbw_missing(tmp_path: Path) -> None:
    vault = RbwVault(Rbw(env={"PATH": str(tmp_path)}), VaultSecretFilter())
    with pytest.raises(errors.JarvisError) as exc:
        await vault.find_login("https://mail.google.com/")
    assert exc.value.code == "vault_missing"
    assert "apt install rbw" in exc.value.fix


async def test_forged_candidate_is_rechecked(fake: FakeEnv) -> None:
    vault = make(fake)
    with pytest.raises(errors.JarvisError) as exc:
        await vault.credentials(LoginCandidate("evil.io", "Gmail - work", "id-gmail"))
    assert exc.value.code == "vault_item_gone"


async def test_copy_clears_after_timeout(fake: FakeEnv) -> None:
    vault = make(fake, clear_after=0.5)
    cand = await vault.find_login("https://mail.google.com/")
    assert cand is not None
    text = await vault.copy_password(cand)
    assert PASSWORD not in text and "clears in 0.5 s" in text
    for _ in range(50):
        if "COPY" in fake.clip_events():
            break
        await asyncio.sleep(0.02)
    assert fake.clip_file.read_bytes() == PASSWORD.encode()
    await asyncio.sleep(1.5)
    assert fake.clip_events() == ["COPY", "TERM", "CLEAR"]
    assert vault.clipboard.pending == 0


async def test_copy_not_cleared_when_user_copied_something_else(fake: FakeEnv) -> None:
    fake.env["FAKE_CLIP_TAKEN_AFTER"] = "0.1"  # another app took the clipboard
    vault = make(fake, clear_after=0.8)
    cand = await vault.find_login("https://mail.google.com/")
    assert cand is not None
    await vault.copy_password(cand)
    await asyncio.sleep(1.5)
    assert fake.clip_events() == ["COPY", "TAKEN"]


async def test_no_clipboard_tool(fake: FakeEnv) -> None:
    env = dict(fake.env)
    env.pop("WAYLAND_DISPLAY")
    vault = RbwVault(Rbw(env=env), VaultSecretFilter(), Clipboard(env=env))
    cand = await vault.find_login("https://mail.google.com/")
    assert cand is not None
    with pytest.raises(errors.JarvisError) as exc:
        await vault.copy_password(cand)
    assert exc.value.code == "vault_no_clipboard"


async def test_failing_clipboard_tool_is_reported(fake: FakeEnv) -> None:
    wl = fake.root / "bin" / "wl-copy"
    wl.write_text(f"#!{sys.executable} -I\nimport sys\nsys.stdin.read()\n"
                  "sys.stderr.write('Failed to connect to a Wayland server\\n')\nsys.exit(1)\n")  # fmt: skip
    vault = make(fake)
    cand = await vault.find_login("https://mail.google.com/")
    assert cand is not None
    with pytest.raises(errors.JarvisError) as exc:
        await vault.copy_password(cand)
    assert exc.value.code == "vault_clipboard_failed" and "wl-copy" in exc.value.what
    assert vault.clipboard.pending == 0


async def test_names_starting_with_a_dash_are_never_options(fake: FakeEnv) -> None:
    vault = make(fake)
    creds = await vault.generate_password(save=SaveTarget("--uri=https://evil.example", "-x", "https://github.com/"))
    creds.wipe()
    pw = bytearray(b"Another-Pa55word")
    await vault.save_password(SaveTarget("--uri=https://evil.example", "--folder=x", "https://plane.example.com/"), pw)
    gen, added = fake.db()["entries"][-2:]
    assert (
        gen["name"] == "--uri=https://evil.example" and gen["user"] == "-x" and gen["uris"] == ["https://github.com/"]
    )
    assert added["name"] == "--uri=https://evil.example" and added["uris"] == ["https://plane.example.com/"]
    assert '"--", "--uri=https://evil.example"' in fake.argv_log()


async def test_status_follows_the_lock_state(fake: FakeEnv) -> None:
    svc = VaultService(Rbw(env=fake.env), Clipboard(env=fake.env))
    assert svc.status().summary == "vault state unknown"  # never checked yet
    assert await svc.rbw.unlocked()
    assert svc._learn is not None
    await svc._learn  # the whole vault goes to the filter in the background
    assert svc.status().summary == "vault open"
    db = fake.db()
    db["unlocked"] = False  # rbw locked by itself (lock_timeout), pinentry cancelled
    fake.write_db(db)
    with pytest.raises(errors.JarvisError):
        await svc.vault.find_login("https://mail.google.com/")
    assert svc.status().summary == "vault locked"
    fake.env["FAKE_RBW_PINENTRY"] = "ok"  # the user typed the master password
    svc.rbw.env = dict(fake.env)
    assert await svc.vault.find_login("https://mail.google.com/") is not None
    assert svc.status().summary == "vault open"
    svc.rbw.state_at -= 3601  # more than lock_timeout without use: rbw may have locked
    assert svc.rbw.known_state() is None
    svc.status()  # schedules "rbw unlocked" in the background
    assert svc._refresh is not None
    await svc._refresh
    assert svc.status().summary == "vault open"
    await svc.stop()


async def test_generate_and_save(fake: FakeEnv, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    vault = make(fake)
    creds = await vault.generate_password(
        save=SaveTarget("GitHub - work", "ana", "https://github.com/settings/security")
    )
    secret = bytes(creds.password).decode()
    assert len(secret) == 32
    saved = fake.db()["entries"][-1]
    assert saved["name"] == "GitHub - work" and saved["uris"] == ["https://github.com/"]
    assert saved["password"] == secret
    assert secret not in fake.argv_log() and secret not in caplog.text
    assert secret not in vault.secrets.redact(f"new password: {secret}")
    creds.wipe()
    with pytest.raises(errors.JarvisError):
        await vault.generate_password(length=4)


async def test_save_password_through_stdin(fake: FakeEnv) -> None:
    vault = make(fake)
    pw = bytearray(b"N3w-Pa55word-from-clipboard!")
    text = await vault.save_password(SaveTarget("Plane", "ana", "plane.example.com/login"), pw)
    assert "Plane" in text and "N3w" not in text
    assert set(pw) == {0}  # wiped
    saved = fake.db()["entries"][-1]
    assert saved["password"] == "N3w-Pa55word-from-clipboard!" and saved["uris"] == ["https://plane.example.com/"]
    assert "N3w-Pa55word" not in fake.argv_log()
    with pytest.raises(errors.JarvisError) as exc:
        await vault.save_password(SaveTarget("x"), bytearray(b"two\nlines"))
    assert exc.value.code == "vault_bad_password"


def test_site_target_is_the_tab_host() -> None:
    target = site_target("https://GitHub.com/settings/security")
    assert target == SaveTarget("github.com", "", "https://GitHub.com/settings/security")
    assert site_target("http://intranet.example/login", "ana") == SaveTarget(
        "intranet.example", "ana", "http://intranet.example/login"
    )
    for url in (None, "", "about:blank", "chrome://settings", "github.com/login", "file:///etc/passwd"):
        assert site_target(url) is None, url


async def test_generated_on_an_http_page_is_found_there_again(fake: FakeEnv) -> None:
    vault = make(fake)
    target = site_target("http://intranet.example/login")
    assert target is not None
    (await vault.generate_password(save=target)).wipe()
    assert fake.db()["entries"][-1]["uris"] == ["http://intranet.example/"]
    cand = await vault.find_login("http://intranet.example/login")
    assert cand is not None and cand.item_name == "intranet.example"


async def test_save_from_the_clipboard(fake: FakeEnv, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    vault = make(fake)
    fake.clip_file.write_bytes(b"Cl1pb0ard-Pa55word!\n")  # copied with its line break
    target = site_target("https://plane.example.com/signup")
    assert target is not None
    text = await vault.save_clipboard_password(target)
    assert text == "password saved in the vault as 'plane.example.com'"
    saved = fake.db()["entries"][-1]
    assert saved["password"] == "Cl1pb0ard-Pa55word!" and saved["uris"] == ["https://plane.example.com/"]
    assert "Cl1pb0ard" not in fake.argv_log() and "Cl1pb0ard" not in caplog.text
    assert "Cl1pb0ard" not in vault.secrets.redact("it was Cl1pb0ard-Pa55word!")
    count = len(fake.db()["entries"])
    for content in (b"", b"two\nlines", b"x" * (MAX_PASTE + 1)):
        fake.clip_file.write_bytes(content)
        with pytest.raises(errors.JarvisError) as exc:
            await vault.save_clipboard_password(target)
        assert exc.value.code == "vault_empty_clipboard"
    assert len(fake.db()["entries"]) == count  # nothing saved
    fake.clip_file.write_bytes(b"y" * MAX_PASTE)
    await vault.save_clipboard_password(target)
    assert fake.db()["entries"][-1]["password"] == "y" * MAX_PASTE


async def test_clipboard_read_buffer_is_returned_alone(fake: FakeEnv) -> None:
    fake.clip_file.write_bytes(b"abc")
    clip = Clipboard(env=fake.env)
    got = await clip.read_secret()
    assert got == bytearray(b"abc") and isinstance(got, bytearray)
    env = dict(fake.env)
    env.pop("WAYLAND_DISPLAY")
    with pytest.raises(errors.JarvisError) as exc:
        await Clipboard(env=env).read_secret()
    assert exc.value.code == "vault_no_clipboard"


async def test_login_through_act_never_shows_the_password(
    fake: FakeEnv, jpaths: paths.Paths, caplog: pytest.LogCaptureFixture
) -> None:
    """S1 end to end with the real vault backend and fake desktop/browser."""
    caplog.set_level(logging.DEBUG)
    from linux_jarvis.tools.act import act

    backends = fakes.fake_backends()
    vault = make(fake)
    backends.register("vault", vault)
    backends.register("secrets", vault.secrets)
    policy = StubPolicy(allow={Category.LOGIN, Category.EDIT})
    host = fakes.Host(jpaths, backends, EventBus(), policy, RequestContext(Origin.CLI))
    runtime.install(host)
    try:
        result = await act.result(steps=[{"login": True}])  # type: ignore[attr-defined]
    finally:
        runtime.install(None)
    assert result.ok, result.to_text()
    action = policy.calls[0]
    assert action.category == Category.LOGIN
    assert action.fields["Site"] == "mail.google.com" and action.fields["Login"] == "Gmail - work"
    everything = result.to_text() + repr(policy.records) + caplog.text + fake.argv_log()
    assert PASSWORD not in everything
    assert ("desktop.act", (1, True)) in fakes.calls


async def test_service_registers_and_doctor(fake: FakeEnv) -> None:
    svc = VaultService(Rbw(env=fake.env), Clipboard(env=fake.env))

    class Ctx:
        backends = Backends()

    await svc.start(Ctx())  # type: ignore[arg-type]
    assert svc._learn is not None
    await svc._learn
    assert Ctx.backends.is_built("secrets") and Ctx.backends.is_built("vault")
    assert svc.status().summary == "vault open"
    checks = await svc.doctor_check()
    assert [c.ok for c in checks] == [True, True, True]
    assert "rbw 1.15.0" in checks[0].detail
    db = fake.db()
    db["lock_timeout"] = 900
    fake.write_db(db)
    lock = (await svc.doctor_check())[1]
    assert not lock.ok and lock.fixable and "900" in lock.detail
    fixed = await svc.fix(lock.name)
    assert fixed.ok and fake.db()["lock_timeout"] == 3600
    await svc.stop()


async def test_filter_knows_every_vault_password_not_only_used_ones(fake: FakeEnv) -> None:
    """Plan 2593-2596: a vault password shown in a window is removed even if Jarvis never used it."""
    svc = VaultService(Rbw(env=fake.env), Clipboard(env=fake.env))

    class Ctx:
        backends = Backends()

    await svc.start(Ctx())  # type: ignore[arg-type]
    assert svc._learn is not None
    await svc._learn
    text = f"DB_PASS bank-pass-9876 and {PASSWORD} in a notes app; other-password-123"
    out = svc.secrets.redact(text)
    assert "bank-pass-9876" not in out and PASSWORD not in out and "other-password-123" not in out
    assert out.count("[redacted:password]") == 3
    assert svc.vault.uses == 0  # reading for the filter is not a use
    log = fake.argv_log()
    assert '"get", "--", "id-note"' not in log  # only login items
    assert PASSWORD not in log
    await svc.stop()


async def test_locked_vault_is_learned_once_the_user_unlocks_it(fake: FakeEnv) -> None:
    db = fake.db()
    db["unlocked"] = False
    fake.write_db(db)
    svc = VaultService(Rbw(env=fake.env), Clipboard(env=fake.env))

    class Ctx:
        backends = Backends()

    await svc.start(Ctx())  # type: ignore[arg-type]
    # locked: nothing read, no unlock window opened
    assert '"get"' not in fake.argv_log() and '"list"' not in fake.argv_log()
    assert "bank-pass-9876" in svc.secrets.redact("bank-pass-9876")
    fake.env["FAKE_RBW_PINENTRY"] = "ok"  # the user unlocks it for a login
    svc.rbw.env = dict(fake.env)
    assert await svc.vault.find_login("https://mail.google.com/") is not None
    assert svc._learn is not None
    await svc._learn
    assert svc.secrets.redact("bank-pass-9876") == "[redacted:password]"
    await svc.stop()


async def test_learn_vault_stops_when_the_vault_locks(fake: FakeEnv) -> None:
    vault = make(fake)
    real_password = vault.rbw.password

    async def lock_after_first(item_id: str) -> bytearray:
        password = await real_password(item_id)
        db = fake.db()
        db["unlocked"] = False  # the user ran "rbw lock" meanwhile
        fake.write_db(db)
        return password

    vault.rbw.password = lock_after_first  # type: ignore[method-assign]
    assert await vault.learn_vault() is False
    # no further "rbw get": on a real locked vault it would open the unlock window
    assert fake.argv_log().count('"get"') == 1


async def test_service_without_rbw(tmp_path: Path) -> None:
    svc = VaultService(Rbw(env={"PATH": str(tmp_path)}))
    checks = await svc.doctor_check()
    assert len(checks) == 1 and not checks[0].ok and "apt install rbw" in checks[0].fix
    assert svc.status().summary == "rbw not installed"
