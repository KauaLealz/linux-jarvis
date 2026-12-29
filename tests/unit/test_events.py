from __future__ import annotations

import asyncio
import queue
import threading
import time

import pytest

from linux_jarvis.core import events as ev


async def test_post_from_another_thread_runs_handler_on_the_loop() -> None:
    bus = ev.EventBus(asyncio.get_running_loop())
    got: list[tuple[str, str]] = []
    done = asyncio.Event()

    def handler(e: ev.Event) -> None:
        got.append((type(e).__name__, threading.current_thread().name))
        done.set()

    bus.subscribe(ev.StopRequested, handler)
    t = threading.Thread(target=bus.post, args=(ev.StopRequested(source="test"),), name="audio")
    t.start()
    t.join()
    await asyncio.wait_for(done.wait(), 1)
    assert got == [("StopRequested", threading.current_thread().name)]


async def test_subclass_matching_none_all_and_unsubscribe() -> None:
    bus = ev.EventBus(asyncio.get_running_loop())
    base: list[ev.Event] = []
    every: list[ev.Event] = []
    unsub = bus.subscribe(ev.Event, base.append)
    bus.subscribe(None, every.append)
    bus.post(ev.Say(turn_id=1, text="hi"))
    await bus.drain()
    unsub()
    bus.post(ev.Say(turn_id=1, text="again"))
    await bus.drain()
    assert len(base) == 1 and len(every) == 2


async def test_failing_handler_does_not_break_others() -> None:
    bus = ev.EventBus(asyncio.get_running_loop())
    got: list[ev.Event] = []

    def bad(e: ev.Event) -> None:
        raise RuntimeError("boom")

    async def good(e: ev.Event) -> None:
        await asyncio.sleep(0)
        got.append(e)

    bus.subscribe(None, bad)
    bus.subscribe(None, good)
    bus.post(ev.MuteRequested(on=True))
    await bus.drain()
    assert len(got) == 1


async def test_stream_and_to_queue() -> None:
    bus = ev.EventBus(asyncio.get_running_loop())
    q: queue.Queue[ev.Event] = queue.Queue()
    bus.to_queue(ev.StopRequested, q)
    async with bus.stream(ev.RequestStep) as stream:
        bus.post(ev.RequestStep(turn_id=1, ok=True, text="opened"))
        bus.post(ev.StopRequested())
        got = await stream.next(timeout=1)
    assert isinstance(got, ev.RequestStep) and got.text == "opened"
    await bus.drain()
    assert isinstance(q.get_nowait(), ev.StopRequested)


def test_post_without_loop_is_dropped_silently() -> None:
    ev.EventBus().post(ev.StopRequested())


async def test_cancel_token_from_any_thread() -> None:
    token = ev.CancelToken()
    called: list[str] = []
    token.on_cancel(lambda: called.append("cb"))
    threading.Timer(0.02, token.cancel, args=("stop",)).start()
    await asyncio.wait_for(token.wait(), 1)
    assert token.cancelled and token.reason == "stop" and called == ["cb"]
    with pytest.raises(ev.Cancelled):
        token.check()
    late: list[str] = []
    token.on_cancel(lambda: late.append("now"))
    assert late == ["now"]


async def test_glib_loop_runs_calls_on_its_thread_and_times_out() -> None:
    glib = ev.GLibLoop().start()
    try:
        name = await glib.run(lambda: threading.current_thread().name)
        assert name == "glib"
        assert await glib.ping()
        with pytest.raises(ev.LoopTimeout):
            await glib.run(time.sleep, 0.3, timeout=0.05)
        assert glib.call_sync(lambda: 41 + 1) == 42
    finally:
        glib.stop()
    assert not glib.running


async def test_glib_calls_are_not_starved_by_busy_default_sources() -> None:
    """A busy event stream (D-Bus, Atspi) runs at default priority: desktop calls and the
    watchdog ping must still get their turn."""
    glib = ev.GLibLoop().start()
    if not glib.has_glib:
        glib.stop()
        pytest.skip("needs PyGObject")
    try:
        GLib = glib._glib
        await glib.run(lambda: GLib.idle_add(lambda: True, priority=GLib.PRIORITY_DEFAULT) and None)
        assert await glib.ping(timeout=2.0)
    finally:
        glib.stop()
    assert not glib.running


async def test_thread_loop() -> None:
    audio = ev.ThreadLoop("audio").start()
    try:

        async def where() -> str:
            await asyncio.sleep(0)
            return threading.current_thread().name

        assert await audio.run(where(), timeout=1) == "audio"
        assert audio.call(lambda: 7).result(1) == 7
    finally:
        audio.stop()
    assert not audio.running
