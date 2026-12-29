"""The first-run screen (plan 288-305) and ``jarvis apps`` (plan 526-538), driven headless
with textual's pilot against a real daemon socket with the real policy and setup subsystems
(``run_daemon.py``). Only policy's notification is a journal that nobody clicks."""

from __future__ import annotations

import asyncio
import io
import json
import os
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from rich.console import Console
from textual.app import App

from linux_jarvis import errors, protocol
from linux_jarvis.paths import Paths
from linux_jarvis.policy.types import Action, Category, Origin, RequestContext
from linux_jarvis.screens import apps as apps_screen
from linux_jarvis.screens import setup as setup_screen
from tests.unit.policy.helpers import make_engine


def screen_text(app: App[Any]) -> str:
    console = Console(width=app.size.width, height=app.size.height, file=io.StringIO(), record=True)
    console.print(app.screen._compositor.render_update(full=True, screen_stack=app._background_screens))
    return console.export_text()


class Policy:
    """What the real policy in the daemon process holds, and the notifications it asked for."""

    def __init__(self, paths: Paths) -> None:
        self.file = paths.state_dir / "confirms.jsonl"

    def confirms(self) -> list[dict[str, Any]]:
        if not self.file.exists():
            return []
        return [json.loads(line) for line in self.file.read_text().splitlines()]

    def listing(self) -> dict[str, Any]:
        return protocol.call("apps", timeout=10.0, action="list")

    @property
    def apps(self) -> dict[str, str]:
        return self.listing()["apps"]

    @property
    def sites(self) -> dict[str, str]:
        return self.listing()["sites"]

    @property
    def mode(self) -> str:
        return self.listing()["mode"]


@pytest.fixture
def running(jpaths: Paths, jarvis_home: Path) -> Iterator[Policy]:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("LC_", "LANGUAGE"))}
    env.update(LANG="en_US.UTF-8", JARVIS_HOME=str(jarvis_home))  # the daemon picks the language from the locale
    proc = subprocess.Popen(
        [sys.executable, "-m", "tests.unit.setup.run_daemon"],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )  # fmt: skip
    try:
        for _ in range(300):
            try:
                protocol.call("ping", timeout=0.5)
                break
            except errors.JarvisError:
                time.sleep(0.02)
        yield Policy(jpaths)
    finally:
        proc.terminate()
        proc.wait(5)


def socket_call() -> Callable[..., Any]:
    def call(cmd: str, **args: Any) -> Any:
        return protocol.call(cmd, timeout=10.0, **args)

    return call


async def setup_data() -> dict[str, Any]:
    return await asyncio.to_thread(protocol.call, "setup", timeout=10.0, refresh=True)


SUGGESTED = {"firefox": "allowed", "org.gnome.Ptyxis": "allowed", "org.telegram.desktop": "on_request",
             "bitwarden": "blocked"}  # fmt: skip


async def call_async(cmd: str, **args: Any) -> Any:
    return await asyncio.to_thread(protocol.call, cmd, timeout=10.0, **args)


async def first_run_app() -> setup_screen.FirstRunApp:
    reply = await setup_data()
    policy = await call_async("apps", action="list")
    return setup_screen.FirstRunApp(reply["analysis"], "Antonio", socket_call(), policy)


async def test_first_run_screen_matches_the_plan_and_enter_accepts_all(running: Policy) -> None:
    reply = await setup_data()
    assert reply["first_run"] is True and reply["voice"] == "Ryan"
    app = await first_run_app()
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()
        text = screen_text(app)
        await pilot.press("right")  # Balanced -> Autonomous
        await pilot.press("enter")
    assert all(len(line) <= 80 for line in text.splitlines())
    for expected in (
        "Hi! I am going to get to know your PC. This analysis stays here.",
        "✓ Claude Code" if reply["analysis"]["claude"]["installed"] else "✗ Claude Code",
        "✓ App reading on",
        "✓ 4 apps found",
        "Allowed",
        "Firefox, Terminal",
        "Only when I ask",
        "Telegram",
        "Blocked",
        "Bitwarden",
        "[Balanced]",
        "Enter accepts all       A app by app      Esc later",
    ):
        assert expected in text, expected
    assert app.return_value == "saved"
    # The first answer applies without a click (the user is at the terminal); the looser
    # mode waits for the click on policy's notification, and the screen says so.
    assert await asyncio.to_thread(lambda: running.apps) == SUGGESTED
    assert await asyncio.to_thread(lambda: running.sites) == setup_screen.STARTING_SITES
    assert await asyncio.to_thread(lambda: running.mode) == "balanced"
    assert [c["title"] for c in running.confirms()] == ["Switch Jarvis to Autonomous mode?"]
    done = setup_screen.saved_text(app)
    assert done.splitlines() == [
        "Done: 2 allowed, 1 only when you ask, 1 blocked.",
        "Click Allow on the notification to switch to Autonomous. Nothing changes until then (60 s).",
    ]


async def test_after_enter_an_allowed_browser_never_looks_at_mail_or_a_bank_on_its_own(
    running: Policy, jpaths: Paths
) -> None:
    """Plan 329: banks start blocked and e-mail in the browser only when you ask, so the
    proactive look refuses a Gmail or bank tab in Firefox, which the first answer allows."""
    app = await first_run_app()
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.press("enter")
    assert await asyncio.to_thread(lambda: running.apps) == SUGGESTED  # Firefox allowed
    engine = make_engine(jpaths)  # reads the apps.toml the daemon wrote
    proactive = RequestContext(origin=Origin.OFFER, proactive=True)

    def look(site: str) -> Action:
        return Action("look", Category.READ, "read the window", app="firefox", site=site, window="w1")

    for site in ("mail.google.com", "web.whatsapp.com", "internetbanking.caixa.gov.br", "www.itau.com.br"):
        assert not (await engine.authorize(look(site), proactive)).allowed, site
    assert (await engine.authorize(look("en.wikipedia.org"), proactive)).allowed
    user = RequestContext(origin=Origin.CLI)  # inside the user's own request
    assert (await engine.authorize(look("mail.google.com"), user)).allowed
    assert not (await engine.authorize(look("www.itau.com.br"), user)).allowed


async def test_esc_leaves_everything_for_later(running: Policy, jpaths: Paths) -> None:
    app = await first_run_app()
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.press("escape")
    assert app.return_value == "later"
    assert await asyncio.to_thread(lambda: running.apps) == {}
    assert await asyncio.to_thread(lambda: running.sites) == {}
    assert setup_screen.first_run_pending(jpaths)
    assert setup_screen.later_text(app).startswith("Nothing is allowed for now")


async def test_app_by_app_starts_from_the_suggestions(running: Policy) -> None:
    app = await first_run_app()
    one = apps_screen.AppsApp(app.rows + app.sites, socket_call(), first_run=app.pristine)
    n_sites = len(setup_screen.STARTING_SITES)
    async with one.run_test(size=(80, 24)) as pilot:
        await pilot.pause()
        text = screen_text(one)
        await pilot.press("down", "down", "left")  # change the third row
        await pilot.press("enter")
    assert f"4 apps and {n_sites} sites." in text
    assert one.return_value == 0
    saved = await asyncio.to_thread(lambda: running.apps)
    assert len(saved) == 4 and running.confirms() == []
    assert await asyncio.to_thread(lambda: running.sites) == setup_screen.STARTING_SITES
    assert apps_screen.summary_after_save(one) == f"Saved {4 + n_sites} changes."


async def test_running_setup_again_keeps_the_saved_answers(running: Policy) -> None:
    """Plan 214-216: the question only comes back for a new app. A re-run starts from
    apps.toml, sends only apps without an answer, and loosening waits for the click."""
    await call_async("apps", action="set", apps={"org.telegram.desktop": "allowed"}, first_run=True)
    app = await first_run_app()
    assert not app.pristine
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()
        text = screen_text(app)
        await pilot.press("enter")
    assert "Telegram" in next(line for line in text.splitlines() if "Allowed" in line)
    saved = await asyncio.to_thread(lambda: running.apps)
    assert saved == {"org.telegram.desktop": "allowed", "bitwarden": "blocked"}  # tightening now
    assert await asyncio.to_thread(lambda: running.sites) == setup_screen.STARTING_SITES  # tightening too
    assert len(running.confirms()) == 1  # Firefox and Terminal wait for one click
    done = setup_screen.saved_text(app)
    assert done.startswith("Done: bitwarden") and "Click Allow on the notification to apply" in done
    assert "2 allowed" not in done


async def seed(running: Policy) -> None:
    await call_async("apps", action="set", apps={"firefox": "allowed"}, sites={"meubanco.com.br": "blocked"},
                     first_run=True)  # fmt: skip


async def test_apps_screen_arrows_search_and_enter_save_only_changes(running: Policy) -> None:
    await seed(running)
    rows = await asyncio.to_thread(apps_screen.load_rows, socket_call())
    app = apps_screen.AppsApp(rows, socket_call())
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()
        first = screen_text(app)
        await pilot.press("slash", "t", "e", "l", "e")
        await pilot.press("enter")  # close the search, keep the filter
        await pilot.pause()
        filtered = screen_text(app)
        await pilot.press("left")  # pending -> blocked
        await pilot.pause()
        changed = screen_text(app)
        await pilot.press("enter")
    assert all(len(line) <= 80 for line in first.splitlines())
    assert "4 apps and 1 site. 3 are waiting for your answer." in first
    assert "Waiting for you" in first and "Firefox" in first
    assert "meubanco.com.br" in first and "site" in first
    assert "↑↓ choose      ←→ change   / search    Enter saves     Esc quits" in first
    assert "Telegram" in filtered and "Firefox" not in filtered
    assert "Blocked *" in changed
    assert app.return_value == 0
    assert (await asyncio.to_thread(lambda: running.apps))["org.telegram.desktop"] == "blocked"
    assert running.confirms() == []
    assert apps_screen.summary_after_save(app) == "Saved 1 change."


async def test_apps_screen_loosening_waits_for_the_click_and_says_so(running: Policy) -> None:
    await seed(running)
    rows = await asyncio.to_thread(apps_screen.load_rows, socket_call())
    app = apps_screen.AppsApp(rows, socket_call())
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.press("slash", "t", "e", "l", "e", "enter")
        await pilot.press("right", "right")  # pending -> allowed -> on_request
        await pilot.press("enter")
    assert app.return_value == 0
    assert "org.telegram.desktop" not in await asyncio.to_thread(lambda: running.apps)
    assert [c["title"] for c in running.confirms()] == ["Loosen what org.telegram.desktop allows?"]
    summary = apps_screen.summary_after_save(app)
    assert summary.startswith("Click Allow on the notification to apply") and "Saved" not in summary


async def test_apps_screen_esc_saves_nothing(running: Policy) -> None:
    await seed(running)
    rows = await asyncio.to_thread(apps_screen.load_rows, socket_call())
    app = apps_screen.AppsApp(rows, socket_call())
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.press("right", "escape")
    assert app.return_value == 1
    assert await asyncio.to_thread(lambda: running.apps) == {"firefox": "allowed"}


def test_used_column_words() -> None:
    now = 1_800_000_000.0
    assert apps_screen.used_label(now - 60, now) == "now"
    assert apps_screen.used_label(0, now) == ""
    assert apps_screen.used_label(now - 86400, now) == "yesterday"
    assert apps_screen.used_label(now - 5 * 86400, now) == "5 days ago"


def test_cycle_never_returns_to_pending() -> None:
    assert apps_screen.cycle("pending", 1) == "allowed"
    assert apps_screen.cycle("pending", -1) == "blocked"
    assert apps_screen.cycle("blocked", 1) == "allowed"


def test_apps_without_a_terminal_prints_the_list(jpaths: Paths, capsys: pytest.CaptureFixture[str]) -> None:
    """A pipe or a script: the list is printed and the command ends (the screen would wait
    forever for keys)."""

    def call(cmd: str, **args: Any) -> Any:
        if cmd == "apps":
            return {"mode": "balanced", "apps": {"firefox": "allowed"}, "sites": {"bank.example": "blocked"},
                    "pending": ["org.gnome.TextEditor"]}  # fmt: skip
        return {}

    assert apps_screen.run(jpaths, call) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0] == "2 apps and 1 site. 1 is waiting for your answer."
    assert out[1].split() == ["org.gnome.TextEditor", "Waiting", "for", "you", "now"]
    assert out[2].split() == ["firefox", "Allowed"]
    assert out[3].split() == ["bank.example", "Blocked", "site"]
