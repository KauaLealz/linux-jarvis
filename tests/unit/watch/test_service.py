"""The watch subsystem with fake backends: offers, gates, replies, command, status."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import replace
from types import SimpleNamespace
from typing import Any, cast

import pytest

from linux_jarvis import errors
from linux_jarvis.core.events import (
    ActiveWindowChanged,
    AppWindowOpened,
    CallEnded,
    CallStarted,
    DownloadDone,
    Event,
    FullscreenChanged,
    NotificationSeen,
    OfferMade,
    OfferReplied,
    QuotaUpdate,
    ScreenError,
    ScreenLocked,
    TerminalStateChanged,
    UserTyped,
    WatchFor,
    WatchIntervalChanged,
)
from linux_jarvis.paths import Paths
from linux_jarvis.policy.types import Origin
from linux_jarvis.protocol import PeerInfo
from linux_jarvis.server import Reply, Request
from linux_jarvis.subsystem import DaemonContext, Level
from linux_jarvis.tools import runtime
from linux_jarvis.watch.service import WatchService
from tests import fakes
from tests.unit.watch.helpers import BORING, FakeBrain, FakeNotifier, ScriptedDesktop, make_ctx

ERROR_TEXT = BORING + '\n[90] alert "Build failed: ModuleNotFoundError: No module named requests"'


class Rig:
    def __init__(self, ctx: DaemonContext, svc: WatchService, brain: FakeBrain, notifier: FakeNotifier) -> None:
        self.ctx, self.svc, self.brain, self.notifier = ctx, svc, brain, notifier
        self.events: list[Event] = []
        ctx.bus.subscribe(None, self.events.append)

    @property
    def desktop(self) -> ScriptedDesktop:
        return cast(ScriptedDesktop, self.ctx.backends.desktop)  # tests may read the fake

    async def until(self, cond: Callable[[], bool], timeout: float = 3.0) -> float:
        start = time.monotonic()
        while not cond():
            if time.monotonic() - start > timeout:
                raise AssertionError("condition not met in time")
            await asyncio.sleep(0.02)
        return time.monotonic() - start


@pytest.fixture
async def rig(jpaths: Paths) -> AsyncIterator[Rig]:
    fakes.calls.clear()
    brain = FakeBrain()
    ctx = make_ctx(jpaths, brain=brain)
    ctx.bus.bind(asyncio.get_running_loop())
    runtime.install(ctx)
    notifier = FakeNotifier()
    svc = WatchService(notifier=notifier, sources=False, tick=0.02)
    await svc.start(ctx)
    ctx.bus.post(ScreenLocked(locked=False))  # what ScreenSaverWatch says at start
    r = Rig(ctx, svc, brain, notifier)
    await r.until(lambda: len(brain.looks) == 1)  # the first look: everything is new
    yield r
    await svc.stop()
    runtime.install(None)


async def test_first_look_is_quiet_on_a_boring_screen(rig: Rig) -> None:
    assert rig.notifier.offers == []
    assert "New text in window: org.gnome.TextEditor | notes.txt" in rig.brain.looks[0]
    assert rig.svc.looker.stats.last_reason == "quiet"


async def test_screen_error_offers_within_10_seconds(rig: Rig) -> None:
    rig.desktop.text = ERROR_TEXT
    rig.ctx.bus.post(ScreenError(app="org.gnome.TextEditor", title="notes.txt", window_id="w1", text="Build failed"))
    took = await rig.until(lambda: bool(rig.notifier.offers))
    assert took < 10
    offer = rig.notifier.offers[0]
    assert offer.kind == "error:org.gnome.TextEditor"
    assert "build failed" in offer.text.lower()
    await rig.ctx.bus.drain()
    assert any(isinstance(e, OfferMade) and e.offer_id == offer.id for e in rig.events)
    # the same error again the same day does not count
    rig.ctx.bus.post(ScreenError(app="org.gnome.TextEditor", title="notes.txt", window_id="w1", text="Build failed"))
    await asyncio.sleep(0.2)
    assert len(rig.brain.looks) == 2


async def test_unchanged_text_produces_no_claude_call(rig: Rig) -> None:
    rig.svc.looker.interval = 0.05
    rig.desktop.text = BORING.replace("line 1 ", "line 7 ")  # digits only
    await rig.until(lambda: rig.svc.looker.stats.unchanged >= 3)
    assert len(rig.brain.looks) == 1
    assert len(rig.desktop.reads) >= 4


async def test_typing_holds_the_look(rig: Rig) -> None:
    rig.desktop.text = ERROR_TEXT
    rig.ctx.bus.post(UserTyped())
    rig.ctx.bus.post(ScreenError(app="org.gnome.TextEditor", title="notes.txt", window_id="w1", text="Build failed"))
    await asyncio.sleep(1.0)
    assert rig.notifier.offers == [] and len(rig.brain.looks) == 1
    assert rig.svc.looker.stats.skipped.get("typing", 0) > 0
    took = await rig.until(lambda: bool(rig.notifier.offers), timeout=4)
    assert took > 1.5  # waited for 3 s without typing


async def test_offer_limit_one_per_10_minutes_errors_skip_it(rig: Rig) -> None:
    rig.brain.reply = "You copy the same table by hand; want a recipe for it?"
    rig.svc.looker.interval = 0.05
    rig.desktop.text = BORING + "\n[50] text a brand new paragraph that is surely longer than thirty chars"
    await rig.until(lambda: len(rig.notifier.offers) == 1)
    rig.desktop.text += "\n[51] text another brand new paragraph, also longer than thirty chars"
    await rig.until(lambda: len(rig.brain.looks) >= 3)
    await asyncio.sleep(0.1)
    assert len(rig.notifier.offers) == 1
    assert rig.svc.looker.stats.skipped.get("offer: too soon", 0) >= 1
    rig.brain.reply = None
    rig.desktop.text = ERROR_TEXT
    rig.ctx.bus.post(ScreenError(app="org.gnome.TextEditor", title="notes.txt", window_id="w1", text="Build failed"))
    await rig.until(lambda: len(rig.notifier.offers) == 2)
    # a new offer turns the unanswered one into "ignored"
    assert rig.svc.book and (rig.svc.book.get(rig.notifier.offers[0].id) or rig.notifier.offers[0]).reply == "ignored"


async def test_yes_becomes_a_normal_request(rig: Rig) -> None:
    rig.desktop.text = ERROR_TEXT
    rig.ctx.bus.post(ScreenError(app="org.gnome.TextEditor", title="notes.txt", window_id="w1", text="Build failed"))
    await rig.until(lambda: bool(rig.notifier.offers))
    offer = rig.notifier.offers[0]
    rig.notifier.callbacks[offer.id]("yes")  # the "Quero" button
    await rig.until(lambda: bool(rig.brain.submits))
    sub = rig.brain.submits[0]
    assert sub["origin"] == Origin.OFFER and sub["accepted_offer"] == offer.text
    assert "ModuleNotFoundError" in sub["extra"]
    assert rig.svc.book and (rig.svc.book.get(offer.id) or offer).reply == "yes"


async def test_voice_yes_answers_latest_open_offer(rig: Rig) -> None:
    rig.desktop.text = ERROR_TEXT
    rig.ctx.bus.post(ScreenError(app="org.gnome.TextEditor", title="notes.txt", window_id="w1", text="Build failed"))
    await rig.until(lambda: bool(rig.notifier.offers))
    rig.ctx.bus.post(OfferReplied(offer_id=0, reply="yes"))  # "Jarvis, pode"
    await rig.until(lambda: bool(rig.brain.submits))


async def test_never_blocks_the_kind_and_stores_a_correction(rig: Rig) -> None:
    rig.desktop.text = ERROR_TEXT
    rig.ctx.bus.post(ScreenError(app="org.gnome.TextEditor", title="notes.txt", window_id="w1", text="Build failed"))
    await rig.until(lambda: bool(rig.notifier.offers))
    offer = rig.notifier.offers[0]
    rig.notifier.callbacks[offer.id]("never")
    await rig.until(lambda: ("memory.remember", "correction") in fakes.calls)
    assert rig.svc.book and offer.kind in rig.svc.book.blocked_kinds()
    # another error in the same app: Claude may be asked, but nothing is offered
    rig.desktop.text = ERROR_TEXT + '\n[91] alert "Error: disk is full on the build machine today"'
    rig.ctx.bus.post(
        ScreenError(app="org.gnome.TextEditor", title="notes.txt", window_id="w1", text="Error: disk is full")
    )
    await rig.until(lambda: len(rig.brain.looks) == 3)
    await asyncio.sleep(0.1)
    assert len(rig.notifier.offers) == 1
    assert "Already refused" in rig.brain.looks[-1]


async def test_blocked_app_and_private_window_are_never_read(rig: Rig) -> None:
    rig.svc.looker.interval = 0.05
    rig.desktop.win = replace(rig.desktop.win, app="org.signal.Signal", id="w9", title="Chat")
    rig.desktop.text = ERROR_TEXT
    reads = len(rig.desktop.reads)
    await rig.until(lambda: any("not allowed" in k for k in rig.svc.looker.stats.skipped))
    rig.desktop.win = replace(rig.desktop.win, app="firefox", private=True, title="Private")
    await rig.until(lambda: any("private" in k for k in rig.svc.looker.stats.skipped))
    assert len(rig.desktop.reads) == reads and len(rig.brain.looks) == 1


async def test_terminal_failure_is_a_trigger(rig: Rig) -> None:
    rig.desktop.text = ERROR_TEXT
    rig.ctx.bus.post(TerminalStateChanged(terminal_id="t1", state="idle", previous="running", exit_code=1))
    await rig.until(lambda: bool(rig.notifier.offers))
    assert "terminal in t1: command failed (exit 1)" in rig.brain.looks[-1]


async def test_no_looks_during_a_call_lock_or_full_screen(rig: Rig) -> None:
    rig.svc.looker.interval = 0.05
    rig.desktop.text = ERROR_TEXT
    rig.ctx.bus.post(CallStarted(app="zoom", pid=5))
    await asyncio.sleep(0.3)
    assert len(rig.brain.looks) == 1 and rig.notifier.offers == []  # capture offers "listen" (O1)
    assert rig.svc.looker.stats.skipped.get("in a call", 0) > 0
    rig.ctx.bus.post(ScreenLocked(locked=True))
    rig.ctx.bus.post(CallEnded(app="zoom", pid=5))
    await asyncio.sleep(0.3)
    assert len(rig.brain.looks) == 1
    assert rig.svc.looker.stats.skipped.get("screen locked", 0) > 0
    rig.ctx.bus.post(FullscreenChanged(fullscreen=True))
    rig.ctx.bus.post(ScreenLocked(locked=False))
    await asyncio.sleep(0.3)
    assert len(rig.brain.looks) == 1
    assert rig.svc.looker.stats.skipped.get("fullscreen", 0) > 0
    rig.ctx.bus.post(FullscreenChanged(fullscreen=False))
    await rig.until(lambda: len(rig.brain.looks) == 2)
    assert "user's language: en" in rig.brain.looks[-1]


async def test_download_one_shot_notifies_once(rig: Rig) -> None:
    rig.ctx.bus.post(DownloadDone(path="/x/before.zip"))
    await rig.ctx.bus.drain()
    assert rig.notifier.infos == []
    rig.ctx.bus.post(WatchFor(kind="download"))
    await rig.ctx.bus.drain()
    rig.ctx.bus.post(DownloadDone(path="/x/report.pdf"))
    await rig.until(lambda: bool(rig.notifier.infos))
    assert rig.notifier.infos == [("Download finished", "report.pdf is ready.")]
    rig.ctx.bus.post(DownloadDone(path="/x/other.pdf"))
    await rig.ctx.bus.drain()
    assert len(rig.notifier.infos) == 1


async def test_quota_spaces_then_stops_looking(rig: Rig) -> None:
    rig.brain.used_percent = 85
    await rig.until(lambda: bool(rig.notifier.infos))
    assert rig.svc.looker.effective_interval() == 300
    assert "5 min" in rig.notifier.infos[-1][1]
    row = rig.svc.status().rows["watch"]
    assert row.level == Level.WARN and row.text.startswith("every 5 min (Claude quota at 85%); last look ")
    rig.brain.used_percent = 96
    await rig.until(lambda: len(rig.notifier.infos) == 2)
    assert "96%" in rig.notifier.infos[-1][1]
    row = rig.svc.status().rows["watch"]
    assert row.level == Level.WARN and "paused" in row.text
    rig.svc.looker.interval = 0.05
    rig.ctx.bus.post(ScreenError(app="org.gnome.TextEditor", title="notes.txt", window_id="w1", text="Build failed"))
    await asyncio.sleep(0.2)
    assert len(rig.brain.looks) == 1


def _req(**args: Any) -> Request:
    return Request("watch", args, PeerInfo(1, 1000, 1000, "", False))


async def test_watch_command_and_status_row(rig: Rig) -> None:
    reply = cast(Reply, None)
    out = await rig.svc.on_watch(_req(interval="30s", seconds=30.0), reply)
    assert out["message"] == "Looking every 30 s."
    assert rig.svc.looker.interval == 30.0
    assert 'interval = "30s"' in rig.ctx.paths.config_file.read_text()
    row = rig.svc.status().rows["watch"]
    assert row.text.startswith("every 30 s; last look ") and row.text.endswith(" ago")
    await rig.ctx.bus.drain()
    assert any(isinstance(e, WatchIntervalChanged) and e.seconds == 30.0 for e in rig.events)
    out = await rig.svc.on_watch(_req(interval="off"), reply)
    assert "Stopped looking" in out["message"]
    assert rig.svc.status().rows["watch"].level == Level.OFF
    with pytest.raises(errors.JarvisError):
        await rig.svc.on_watch(_req(interval="2s"), reply)
    with pytest.raises(errors.JarvisError) as off:  # L2 is refused while nothing watches Downloads
        await rig.svc.on_watch(_req(**{"for": "download"}), reply)
    assert off.value.code == "watch_downloads_off" and "doctor" in off.value.fix
    rig.svc.downloads = cast(Any, SimpleNamespace(running=True, error=""))
    out = await rig.svc.on_watch(_req(**{"for": "download"}), reply)
    assert out["armed"] == "download"
    rig.svc.downloads = None
    # voice "para de olhar" goes through the same event
    rig.ctx.bus.post(WatchIntervalChanged(seconds=60.0))
    await rig.ctx.bus.drain()
    assert rig.svc.looker.interval == 60.0
    # values outside 10 s - 1 h from any poster are ignored, and not saved
    rig.ctx.bus.post(WatchIntervalChanged(seconds=1.0))
    rig.ctx.bus.post(WatchIntervalChanged(seconds=7200.0))
    await rig.ctx.bus.drain()
    assert rig.svc.looker.interval == 60.0
    assert 'interval = "1m"' in rig.ctx.paths.config_file.read_text()
    assert rig.svc.status().today["offers"] == 0


async def test_off_cancels_a_look_in_flight(rig: Rig) -> None:
    gate = asyncio.Event()
    original = rig.brain.oneshot

    async def slow(**kw: Any) -> str:
        await gate.wait()
        return await original(**kw)

    rig.brain.oneshot = slow  # type: ignore[method-assign]
    rig.desktop.text = ERROR_TEXT
    rig.ctx.bus.post(ScreenError(app="org.gnome.TextEditor", title="notes.txt", window_id="w1", text="Build failed"))
    await rig.until(lambda: rig.svc.looker._task is not None)
    await rig.svc.on_watch(_req(interval="off"), cast(Reply, None))
    await rig.until(lambda: rig.svc.looker.stats.last_reason == "turned off")
    gate.set()
    await asyncio.sleep(0.1)
    assert rig.notifier.offers == []


# ----------------------------------------------------------------- review fixes


async def test_screen_error_from_a_blocked_app_is_dropped(rig: Rig) -> None:
    rig.ctx.bus.post(
        ScreenError(app="org.signal.Signal", title="Error", window_id="w9", text="Message failed: secret chat")
    )
    await rig.ctx.bus.drain()
    await asyncio.sleep(0.2)
    assert rig.svc.looker.triggers == [] and len(rig.brain.looks) == 1


async def test_screen_error_reads_its_window_by_id(rig: Rig) -> None:
    rig.desktop.text = ERROR_TEXT
    rig.ctx.bus.post(ScreenError(app="org.gnome.TextEditor", title="Error", window_id="w1", text="Build failed"))
    await rig.until(lambda: len(rig.brain.looks) == 2)
    assert rig.desktop.refs[-1] == "w1"  # the id, never the title part "Error"
    assert "screen in org.gnome.TextEditor: Build failed" in rig.brain.looks[-1]


async def test_screen_error_without_a_window_id_is_dropped(rig: Rig) -> None:
    # a title part such as "Error" may resolve to another app's window
    rig.ctx.bus.post(ScreenError(app="firefox", title="Error", text="Upload failed: token abc"))
    await rig.ctx.bus.drain()
    await asyncio.sleep(0.2)
    assert rig.svc.looker.triggers == [] and len(rig.brain.looks) == 1
    assert all("token abc" not in s for s in rig.brain.looks)


async def test_other_triggers_wait_for_the_offer_limit(rig: Rig) -> None:
    rig.brain.reply = "You copy the same table by hand; want a recipe for it?"
    rig.svc.looker.interval = 0.05
    rig.desktop.text = BORING + "\n[50] text a brand new paragraph that is surely longer than thirty chars"
    await rig.until(lambda: len(rig.notifier.offers) == 1)
    rig.svc.looker.interval = 3600
    rig.brain.reply = None
    looks = len(rig.brain.looks)
    rig.ctx.bus.post(NotificationSeen(app="zoom", summary="Re: build failed"))
    await rig.until(lambda: len(rig.brain.looks) == looks + 1)  # skipped the one-minute wait
    await rig.until(lambda: rig.svc.looker._task is None)
    assert len(rig.notifier.offers) == 1
    assert rig.svc.looker.stats.skipped.get("offer: too soon", 0) >= 1


async def test_new_error_alert_on_screen_skips_the_offer_limit_once(rig: Rig) -> None:
    rig.brain.reply = "You copy the same table by hand; want a recipe for it?"
    rig.svc.looker.interval = 0.05
    rig.desktop.text = BORING + "\n[50] text a brand new paragraph that is surely longer than thirty chars"
    await rig.until(lambda: len(rig.notifier.offers) == 1)
    rig.brain.reply = None
    rig.desktop.text = ERROR_TEXT  # an alert line with "failed" appears
    await rig.until(lambda: len(rig.notifier.offers) == 2)
    assert "error on screen: [90] alert" in rig.brain.looks[-1]
    assert rig.notifier.offers[1].kind == "error:org.gnome.TextEditor"


async def test_a_refused_read_does_not_spend_the_trigger(rig: Rig) -> None:
    active = rig.desktop.win
    rig.desktop.win = replace(active, app="org.signal.Signal", id="w9", title="Chat")
    rig.ctx.bus.post(ScreenError(app="org.gnome.TextEditor", title="notes.txt", window_id="w1", text="Build failed"))
    await rig.until(lambda: any("not allowed" in k for k in rig.svc.looker.stats.skipped))
    assert rig.svc.looker.stats.last_look_at is not None  # the first look
    last = rig.svc.looker.stats.last_look_at
    rig.desktop.win = active
    rig.desktop.text = ERROR_TEXT
    rig.ctx.bus.post(ScreenError(app="org.gnome.TextEditor", title="notes.txt", window_id="w1", text="Build failed"))
    await rig.until(lambda: bool(rig.notifier.offers))
    assert rig.svc.looker.stats.last_look_at != last


async def test_refused_read_is_not_shown_as_a_look(rig: Rig) -> None:
    rig.svc.looker.stats.last_look_at = None
    rig.svc.looker.interval = 0.05
    rig.desktop.win = replace(rig.desktop.win, app="org.signal.Signal", id="w9", title="Chat")
    await rig.until(lambda: any("not allowed" in k for k in rig.svc.looker.stats.skipped))
    assert rig.svc.looker.stats.last_look_at is None
    assert "no look yet" in rig.svc.status().rows["watch"].text


async def test_unknown_lock_state_blocks_looks(rig: Rig) -> None:
    rig.svc.looker.locked = None
    rig.svc.looker.interval = 0.05
    rig.desktop.text = ERROR_TEXT
    await rig.until(lambda: rig.svc.looker.stats.skipped.get("screen lock state unknown", 0) > 3)
    assert len(rig.brain.looks) == 1
    row = rig.svc.status().rows["watch"]
    assert row.level == Level.WARN and "lock state is unknown" in row.text


async def test_late_yes_on_an_ignored_offer_still_runs(rig: Rig) -> None:
    rig.desktop.text = ERROR_TEXT
    rig.ctx.bus.post(ScreenError(app="org.gnome.TextEditor", title="notes.txt", window_id="w1", text="Build failed"))
    await rig.until(lambda: len(rig.notifier.offers) == 1)
    rig.desktop.text = ERROR_TEXT + '\n[91] alert "Error: disk is full on the build machine today"'
    rig.ctx.bus.post(
        ScreenError(app="org.gnome.TextEditor", title="notes.txt", window_id="w1", text="Error: disk is full")
    )
    await rig.until(lambda: len(rig.notifier.offers) == 2)
    first = rig.notifier.offers[0]
    assert rig.svc.book and (rig.svc.book.get(first.id) or first).reply == "ignored"
    rig.notifier.callbacks[first.id]("yes")  # its notification was still on screen
    await rig.until(lambda: bool(rig.brain.submits))
    assert rig.brain.submits[0]["accepted_offer"] == first.text
    assert (rig.svc.book.get(first.id) or first).reply == "yes"


async def test_refusal_note_is_written_by_watch_not_by_the_screen(rig: Rig) -> None:
    rig.desktop.text = ERROR_TEXT
    rig.ctx.bus.post(ScreenError(app="org.gnome.TextEditor", title="notes.txt", window_id="w1", text="Build failed"))
    await rig.until(lambda: bool(rig.notifier.offers))
    offer = rig.notifier.offers[0]
    rig.notifier.callbacks[offer.id]("never")
    await rig.until(lambda: ("memory.remember", "correction") in fakes.calls)
    memory = cast(fakes.FakeMemory, rig.ctx.backends.memory)
    bodies = [i.body for i in memory.items.values() if i.kind == "correction"]
    assert bodies == ["Proactive look: the user does not want help with errors offered about org.gnome.TextEditor."]
    assert offer.text not in bodies[0]


async def test_metadata_gate_never_calls_authorize(rig: Rig) -> None:
    policy = cast(Any, rig.ctx.policy)
    before = len(policy.calls)
    rig.ctx.bus.post(NotificationSeen(app="zoom", summary="Meeting starts"))
    rig.ctx.bus.post(NotificationSeen(app="some-new-app", summary="hello"))
    await rig.ctx.bus.drain()
    assert all(a.details.get("watch") != "metadata" for a in policy.calls[before:])
    assert [e.app for e in rig.svc.timeline.recent("notification")] == ["zoom"]


async def test_on_request_and_blocked_sites_stay_out_of_the_look(rig: Rig) -> None:
    """Firefox is allowed, Gmail is on request and the bank is blocked: their tab titles
    never reach the timeline (and so never the look's summary)."""
    post = rig.ctx.bus.post

    def tab(title: str, site: str | None) -> ActiveWindowChanged:
        return ActiveWindowChanged(app="firefox", title=title, window_id="f1", site=site)

    post(tab("Inbox (3) - ana@x.com - Gmail", "mail.google.com"))
    post(tab("Saldo R$ 1.234 - Meu Banco", "meubanco.com.br"))
    post(tab("Inbox (4) - ana@x.com - Gmail", None))  # site unknown
    post(AppWindowOpened(app="firefox", title="Inbox (5) - ana@x.com - Gmail", window_id="f2"))
    post(NotificationSeen(app="firefox", summary="Ana: o PIN do cartão é 1234"))
    post(tab("Python docs - error handling", "docs.python.org"))  # no entry: follows the browser
    await rig.ctx.bus.drain()
    wins = [(e.app, e.text) for e in rig.svc.timeline.recent("window")]
    assert wins == [("firefox", ""), ("firefox", "Python docs - error handling")]
    assert rig.svc.timeline.recent("notification") == []
    rig.desktop.text = ERROR_TEXT
    await rig.until(lambda: len(rig.brain.looks) == 2)
    summary = rig.brain.looks[-1]
    assert "Python docs" in summary
    assert not any(word in summary for word in ("Gmail", "Inbox", "Banco", "PIN"))


async def test_quota_pause_ends_at_the_reset_time(rig: Rig) -> None:
    """No Claude turn runs while paused, so no new quota arrives: the reset time ends it."""
    rig.svc.looker.interval = 0.05
    rig.ctx.bus.post(QuotaUpdate(used_percent=96, resets_at=time.time() + 0.6))
    await rig.until(lambda: rig.svc.looker.paused_for_quota())
    looks = rig.svc.looker.stats.looks
    await asyncio.sleep(0.3)
    assert rig.svc.looker.stats.looks == looks
    assert "paused" in rig.svc.status().rows["watch"].text
    await rig.until(lambda: rig.svc.looker.stats.looks > looks, timeout=2.0)
    assert not rig.svc.looker.paused_for_quota() and rig.svc.looker.effective_interval() == 0.05
    assert "paused" not in rig.svc.status().rows["watch"].text


async def test_a_later_failure_in_the_same_terminal_triggers_again(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    from linux_jarvis.watch import service

    rig.desktop.text = ERROR_TEXT
    rig.ctx.bus.post(TerminalStateChanged(terminal_id="t1", state="idle", previous="running", exit_code=1))
    await rig.until(lambda: len(rig.brain.looks) == 2)
    rig.ctx.bus.post(TerminalStateChanged(terminal_id="t1", state="idle", previous="running", exit_code=2))
    await asyncio.sleep(0.3)
    assert len(rig.brain.looks) == 2  # within 10 min: same terminal, not again
    monkeypatch.setattr(service, "TERMINAL_COOLDOWN", 0.0)
    rig.ctx.bus.post(TerminalStateChanged(terminal_id="t1", state="idle", previous="running", exit_code=1))
    await rig.until(lambda: len(rig.brain.looks) == 3)


async def test_the_same_failed_command_counts_once_a_day(rig: Rig) -> None:
    rig.desktop.text = ERROR_TEXT
    failed = {"terminal_id": "t1", "state": "idle", "previous": "running", "exit_code": 1}
    rig.ctx.bus.post(TerminalStateChanged(**failed, command="pytest tests/unit"))
    await rig.until(lambda: len(rig.brain.looks) == 2)
    assert "terminal in t1: `pytest tests/unit` failed (exit 1)" in rig.brain.looks[-1]
    rig.ctx.bus.post(TerminalStateChanged(**failed, command="pytest  tests/unit"))  # same, other spacing
    await asyncio.sleep(0.3)
    assert len(rig.brain.looks) == 2 and rig.svc.looker.triggers == []
    rig.desktop.text = ERROR_TEXT + '\n[91] text "a different screen"'
    rig.ctx.bus.post(TerminalStateChanged(**failed, command="make build"))  # another command: counts
    await rig.until(lambda: len(rig.brain.looks) == 3)
    assert "`make build` failed" in rig.brain.looks[-1]


async def test_without_the_policy_queries_nothing_is_noticed() -> None:
    from linux_jarvis.policy.types import StubPolicy
    from linux_jarvis.watch.service import AppGate

    class Counting(StubPolicy):
        asked = 0

        async def authorize(self, action: Any, ctx: Any) -> Any:
            Counting.asked += 1
            return await super().authorize(action, ctx)

    gate = AppGate(lambda: Counting())
    assert await gate.allowed("firefox") is False
    assert Counting.asked == 0  # no proactive authorize(): no "new app" in policy


class _Quiet:
    """Stands in for a D-Bus or file source: starts and stops, nothing else."""

    def __init__(self, *args: Any, **kwargs: Any) -> None: ...

    def start(self) -> None: ...

    async def stop(self) -> None: ...


class _QuietAsync(_Quiet):
    async def start(self) -> None: ...  # type: ignore[override]


@pytest.mark.parametrize("desktop", [True, False])
async def test_one_text_changed_listener_for_the_daemon(
    jpaths: Paths, monkeypatch: pytest.MonkeyPatch, desktop: bool
) -> None:
    """integration.md "From core" 3: desktop's EventTap already posts UserTyped (and
    leaves out act's own fills), so watch registers its own listener only without it."""
    from linux_jarvis.watch import service as watch_service

    for name in ("NotificationMonitor", "DownloadWatcher"):
        monkeypatch.setattr(watch_service, name, _Quiet)
    monkeypatch.setattr(watch_service, "ScreenSaverWatch", _QuietAsync)
    started: list[str] = []
    monkeypatch.setattr(watch_service.TypingListener, "start_in_glib", lambda self: started.append("typing"))
    ctx = make_ctx(jpaths)
    if not desktop:
        ctx.backends._built.discard("desktop")  # desktop not running
    monkeypatch.setattr(ctx.glib, "call", lambda fn, *args: fn(*args))  # the GLib thread, inline
    svc = WatchService(notifier=FakeNotifier(), sources=False, tick=60)
    svc.ctx = ctx
    svc._start_sources(ctx)
    assert (svc.typing is None) is desktop
    assert started == ([] if desktop else ["typing"])
    await asyncio.sleep(0)  # the screen saver stand-in's start
