"""Inter-loop messaging: the event bus, the loops and the event types everyone uses.

The daemon has three loops (plan line 1413). Each library is called only from its
own thread, and they talk by queues:

* core asyncio loop (main thread): requests, tools, policy, socket server, bus dispatch;
* GLib thread (``GLibLoop``): Atspi, Gio, D-Bus signals of GNOME. Call into it with
  ``await glib.run(fn, *args, timeout=0.8)``;
* audio thread (``ThreadLoop("audio")``): microphone, wake word, STT, TTS, capture.

``EventBus.post(event)`` is safe from any thread; handlers always run on the core
loop. To consume events on another thread, use ``bus.to_queue(kinds, queue.Queue())``.

Owner: foundation (K02). Shared contract: an event only your module posts and reads
may live in your own module (subclass ``Event``); an event other modules post or
consume belongs here (ask in docs/dev/requests/<owner>.md).
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import inspect
import logging
import queue
import threading
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal, TypeVar

log = logging.getLogger(__name__)

T = TypeVar("T")
E = TypeVar("E", bound="Event")


# --------------------------------------------------------------------------- cancel


class Cancelled(Exception):
    """Raised by ``CancelToken.check()`` once the request was cancelled."""


class CancelToken:
    """Thread-safe cancellation flag shared by a request, its tools and their processes.

    ``stop`` (voice, hotkey, ``jarvis stop``, Ctrl+C) calls ``cancel()``; a running
    command gets SIGTERM from an ``on_cancel`` callback, ``act`` skips remaining steps
    (plan "Cancelar", lines 1659-1665).
    """

    def __init__(self) -> None:
        self._event = threading.Event()
        self._lock = threading.Lock()
        self._callbacks: list[Callable[[], None]] = []
        self.reason = ""

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def cancel(self, reason: str = "") -> None:
        with self._lock:
            if self._event.is_set():
                return
            self.reason = reason
            self._event.set()
            callbacks, self._callbacks = self._callbacks, []
        for cb in callbacks:
            try:
                cb()
            except Exception:
                log.exception("cancel callback failed")

    def on_cancel(self, callback: Callable[[], None]) -> Callable[[], None]:
        """Run ``callback`` once when cancelled (immediately if already). Returns a remover."""
        with self._lock:
            if not self._event.is_set():
                self._callbacks.append(callback)

                def remove() -> None:
                    with self._lock, contextlib.suppress(ValueError):
                        self._callbacks.remove(callback)

                return remove
        callback()
        return lambda: None

    def check(self) -> None:
        if self._event.is_set():
            raise Cancelled(self.reason)

    async def wait(self) -> None:
        if self._event.is_set():
            return
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[None] = loop.create_future()

        def wake() -> None:
            loop.call_soon_threadsafe(lambda: fut.done() or fut.set_result(None))

        remove = self.on_cancel(wake)
        try:
            await fut
        finally:
            remove()


# --------------------------------------------------------------------------- events


@dataclass(frozen=True, kw_only=True)
class Event:
    """Base of every event. ``at`` is wall-clock time (time.time())."""

    at: float = field(default_factory=time.time)


Origin = Literal["voice", "cli", "offer", "schedule"]
DoneState = Literal["done", "cancelled", "failed"]
TerminalStateName = Literal["idle", "running", "asking", "exited"]


# Requests (core K03 emits; cli, voice, tray, log consume)
@dataclass(frozen=True, kw_only=True)
class RequestStarted(Event):
    turn_id: int
    origin: Origin
    text: str


@dataclass(frozen=True, kw_only=True)
class RequestStep(Event):
    """A tool did something (shown live: ``jarvis "..."`` and ``log -f``)."""

    turn_id: int | None
    ok: bool
    text: str
    tool: str = ""


@dataclass(frozen=True, kw_only=True)
class Say(Event):
    """A sentence to speak. ``show`` is the <show>...</show> part: on screen, never spoken."""

    turn_id: int | None
    text: str
    show: str = ""
    language: str = ""


@dataclass(frozen=True, kw_only=True)
class AskStarted(Event):
    """A question is on screen: act and keys freeze while it is open (plan 1917)."""

    ask_id: int
    turn_id: int | None
    title: str
    fields: Mapping[str, str] = field(default_factory=dict)
    timeout: float = 60.0


@dataclass(frozen=True, kw_only=True)
class AskAnswered(Event):
    ask_id: int
    value: str
    timed_out: bool = False


@dataclass(frozen=True, kw_only=True)
class RequestDone(Event):
    turn_id: int
    state: DoneState
    answer: str = ""
    trips: int | None = None  # trips to Claude in this turn (memory measures recipes, M3)


# Control (cli fast path, hotkeys, voice direct commands, tray)
@dataclass(frozen=True, kw_only=True)
class StopRequested(Event):
    """Stop now: sound stops, queued speech dropped, request cancelled (plan 1659)."""

    source: str = "cli"


@dataclass(frozen=True, kw_only=True)
class MuteRequested(Event):
    on: bool
    source: str = "cli"


@dataclass(frozen=True, kw_only=True)
class TalkRequested(Event):
    """Listen to the next request without the wake word (Super+J, ``jarvis talk``)."""

    source: str = "cli"


@dataclass(frozen=True, kw_only=True)
class ModeChanged(Event):
    mode: str
    until: float | None = None
    previous: str | None = None


@dataclass(frozen=True, kw_only=True)
class WatchIntervalChanged(Event):
    seconds: float | None  # None = off


@dataclass(frozen=True, kw_only=True)
class ListenRequested(Event):
    on: bool
    app: str | None = None


# Desktop and system (desktop K10-K12, watch K22, capture K20 emit)
@dataclass(frozen=True, kw_only=True)
class AppWindowOpened(Event):
    app: str  # desktop-file id
    title: str
    window_id: str
    is_new: bool = False  # app not in apps.toml yet (plan 1946)


@dataclass(frozen=True, kw_only=True)
class ActiveWindowChanged(Event):
    app: str
    title: str  # empty for a private window
    window_id: str
    site: str | None = None  # host of the browser tab, when desktop knows it


@dataclass(frozen=True, kw_only=True)
class ScreenError(Event):
    """An error box, dialog or warning appeared (watch trigger; skips the 1-minute wait)."""

    app: str  # the same desktop id as in ActiveWindowChanged
    title: str
    text: str
    window_id: str = ""  # the desktop window id, which look(window=...) resolves exactly


@dataclass(frozen=True, kw_only=True)
class ScreenLocked(Event):
    """Watch posts it from org.gnome.ScreenSaver (state at start, then ActiveChanged)."""

    locked: bool


@dataclass(frozen=True, kw_only=True)
class UserTyped(Event):
    """The user typed something (no content, only the moment). Watch gate A4: 3 s quiet."""


@dataclass(frozen=True, kw_only=True)
class FullscreenChanged(Event):
    """The active window entered or left full screen (desktop posts it)."""

    fullscreen: bool
    app: str = ""


@dataclass(frozen=True, kw_only=True)
class InputInUse(Event):
    """Desktop posts True when it starts injecting mouse or keyboard input, False when
    done (the tray turns orange, plan 1119)."""

    active: bool


@dataclass(frozen=True, kw_only=True)
class CallStarted(Event):
    app: str
    pid: int | None = None


@dataclass(frozen=True, kw_only=True)
class CallEnded(Event):
    app: str
    pid: int | None = None


@dataclass(frozen=True, kw_only=True)
class MicrophoneChanged(Event):
    available: bool
    name: str = ""


@dataclass(frozen=True, kw_only=True)
class DownloadDone(Event):
    path: str


@dataclass(frozen=True, kw_only=True)
class NotificationSeen(Event):
    app: str
    summary: str


@dataclass(frozen=True, kw_only=True)
class Resumed(Event):
    """The PC came back from suspend: reconnect, deliver overdue reminders.

    Schedule posts it (logind ``PrepareForSleep(false)``); nobody else listens to logind."""


# Shell (K06 emits)
@dataclass(frozen=True, kw_only=True)
class TerminalStateChanged(Event):
    terminal_id: str
    state: TerminalStateName
    previous: TerminalStateName | None = None
    exit_code: int | None = None
    command: str = ""  # the command that just finished, when known


@dataclass(frozen=True, kw_only=True)
class ClaudeCodeHook(Event):
    """A Claude Code hook fired in a Jarvis terminal (``jarvis _hook``)."""

    hook: str  # "Stop", "Notification", "PermissionRequest"
    terminal_id: str | None
    payload: Mapping[str, Any] = field(default_factory=dict)


# Schedule (K09 emits)
@dataclass(frozen=True, kw_only=True)
class ReminderDue(Event):
    """Informational: schedule runs every due reminder itself as a request
    (``brain.submit(origin=SCHEDULE)``). Nobody else may run ``do``, or it runs twice."""

    reminder_id: str
    text: str
    do: str = ""
    late_seconds: float = 0.0


# Watch (K23 emits)
@dataclass(frozen=True, kw_only=True)
class OfferMade(Event):
    offer_id: int
    kind: str
    text: str
    app: str | None = None


@dataclass(frozen=True, kw_only=True)
class OfferReplied(Event):
    offer_id: int  # 0 = the latest open offer (voice)
    reply: Literal["yes", "not_now", "never", "ignored"]


@dataclass(frozen=True, kw_only=True)
class LookChanged(Event):
    """The proactive look started or finished (tray icon, A5)."""

    looking: bool


@dataclass(frozen=True, kw_only=True)
class WatchFor(Event):
    """L2: watch once for something and notify when it happens ("me avisa quando o
    download acabar"). Core or a tool posts it; watch notifies once and forgets it."""

    kind: Literal["download"]
    note: str = ""  # what to say when it happens; default "Download finished: <file>"
    turn_id: int | None = None
    expires_in: float = 6 * 3600


# Claude (core K03 emits)
@dataclass(frozen=True, kw_only=True)
class QuotaUpdate(Event):
    used_percent: float
    resets_at: float | None = None


@dataclass(frozen=True, kw_only=True)
class ClaudeStateChanged(Event):
    state: Literal["ready", "busy", "offline", "logged_out"]
    model: str = ""
    detail: str = ""


# Daemon (daemon emits)
@dataclass(frozen=True, kw_only=True)
class SubsystemStateChanged(Event):
    name: str
    state: str  # subsystem.Level value or "not_built"
    detail: str = ""


@dataclass(frozen=True, kw_only=True)
class DaemonReady(Event):
    """Every subsystem in the list was started (or failed, or is not built)."""


@dataclass(frozen=True, kw_only=True)
class ShutdownRequested(Event):
    reason: str = ""


# --------------------------------------------------------------------------- bus


Handler = Callable[[Any], Awaitable[None] | None]
Kinds = type[Event] | tuple[type[Event], ...] | None


class EventBus:
    """Typed publish/subscribe. ``post`` from any thread, handlers run on the core loop.

    Subscribing to a class also receives its subclasses; ``None`` receives everything.
    A failing handler is logged and never breaks the others.
    """

    def __init__(self, loop: asyncio.AbstractEventLoop | None = None) -> None:
        self._loop = loop
        self._subs: list[tuple[Kinds, Handler]] = []
        self._lock = threading.Lock()
        self._tasks: set[asyncio.Task[None]] = set()

    def bind(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    @property
    def loop(self) -> asyncio.AbstractEventLoop:
        if self._loop is None:
            raise RuntimeError("EventBus is not bound to a loop yet")
        return self._loop

    def subscribe(self, kinds: Kinds, handler: Handler) -> Callable[[], None]:
        entry = (kinds, handler)
        with self._lock:
            self._subs.append(entry)

        def unsubscribe() -> None:
            with self._lock, contextlib.suppress(ValueError):
                self._subs.remove(entry)

        return unsubscribe

    def post(self, event: Event) -> None:
        """Deliver ``event`` to subscribers. Thread-safe, never blocks, never raises."""
        loop = self._loop
        if loop is None or loop.is_closed():
            log.debug("event dropped (no loop): %r", event)
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        try:
            if running is loop:
                loop.call_soon(self._dispatch, event)
            else:
                loop.call_soon_threadsafe(self._dispatch, event)
        except RuntimeError:  # loop closed between the check and the call
            log.debug("event dropped (loop closed): %r", event)

    def _dispatch(self, event: Event) -> None:
        with self._lock:
            subs = list(self._subs)
        for kinds, handler in subs:
            if kinds is not None and not isinstance(event, kinds):
                continue
            try:
                result = handler(event)
                if inspect.isawaitable(result):
                    task = asyncio.ensure_future(result)
                    self._tasks.add(task)
                    task.add_done_callback(self._task_done)
            except Exception:
                log.exception("event handler %r failed on %s", handler, type(event).__name__)

    def _task_done(self, task: asyncio.Task[None]) -> None:
        self._tasks.discard(task)
        if not task.cancelled() and task.exception() is not None:
            log.error("async event handler failed", exc_info=task.exception())

    async def drain(self) -> None:
        """Wait until queued events and async handlers finished (tests, shutdown)."""
        for _ in range(3):
            await asyncio.sleep(0)
        while self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)
            await asyncio.sleep(0)

    @contextlib.asynccontextmanager
    async def stream(self, kinds: Kinds = None, maxsize: int = 1000) -> AsyncIterator[EventStream]:
        """``async with bus.stream(RequestStep) as s: async for ev in s: ...``"""
        q: asyncio.Queue[Event] = asyncio.Queue(maxsize)

        def put(ev: Event) -> None:
            with contextlib.suppress(asyncio.QueueFull):
                q.put_nowait(ev)

        unsubscribe = self.subscribe(kinds, put)
        try:
            yield EventStream(q)
        finally:
            unsubscribe()

    def to_queue(self, kinds: Kinds, target: queue.Queue[Any]) -> Callable[[], None]:
        """Forward matching events into a ``queue.Queue`` read by another thread."""

        def put(ev: Event) -> None:
            with contextlib.suppress(queue.Full):
                target.put_nowait(ev)

        return self.subscribe(kinds, put)


class EventStream:
    def __init__(self, q: asyncio.Queue[Event]) -> None:
        self._q = q

    def __aiter__(self) -> EventStream:
        return self

    async def __anext__(self) -> Event:
        return await self._q.get()

    async def next(self, timeout: float | None = None) -> Event:
        return await asyncio.wait_for(self._q.get(), timeout)


# --------------------------------------------------------------------------- loops


class LoopTimeout(TimeoutError):
    """A call into another loop did not finish in time (the call itself may still run)."""


class GLibLoop:
    """The GNOME thread: runs the default GLib main context.

    Atspi, Gio and GNOME D-Bus objects are created and used only here. A call that
    takes longer than ``timeout`` raises ``LoopTimeout`` on the caller's side so a hung
    app cannot hold the core loop (plan: 0.8 s per read call). Without PyGObject
    (CI without gi), calls run on a plain worker thread so the contract still holds.
    """

    DEFAULT_TIMEOUT = 0.8

    def __init__(self) -> None:
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._mainloop: Any = None
        self._glib: Any = None
        self._jobs: queue.Queue[Callable[[], None] | None] | None = None

    @property
    def has_glib(self) -> bool:
        return self._glib is not None

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> GLibLoop:
        if self.running:
            return self
        try:
            from gi.repository import GLib  # type: ignore[import-not-found]

            self._glib = GLib
        except Exception:  # pragma: no cover - depends on the machine
            self._glib = None
            self._jobs = queue.Queue()
        self._thread = threading.Thread(target=self._main, name="glib", daemon=True)
        self._thread.start()
        self._ready.wait(5)
        return self

    def _main(self) -> None:
        if self._glib is not None:
            self._mainloop = self._glib.MainLoop.new(None, False)
            self._glib.idle_add(lambda: self._ready.set() and False, priority=self._glib.PRIORITY_DEFAULT)
            self._mainloop.run()
            return
        self._ready.set()
        assert self._jobs is not None
        while (job := self._jobs.get()) is not None:
            job()

    def in_thread(self) -> bool:
        return threading.current_thread() is self._thread

    def call(self, fn: Callable[..., T], *args: Any) -> concurrent.futures.Future[T]:
        """Schedule ``fn(*args)`` on the GLib thread. Thread-safe. Returns a Future."""
        fut: concurrent.futures.Future[T] = concurrent.futures.Future()

        def job() -> None:
            if not fut.set_running_or_notify_cancel():
                return
            try:
                fut.set_result(fn(*args))
            except BaseException as exc:
                fut.set_exception(exc)

        if not self.running:
            raise RuntimeError("GLib loop is not running")
        if self._glib is not None:

            def idle() -> bool:
                job()
                return False

            # Default priority, not idle: a busy D-Bus/Atspi event stream (default priority)
            # would otherwise starve desktop calls and the watchdog ping.
            self._glib.idle_add(idle, priority=self._glib.PRIORITY_DEFAULT)
        else:
            assert self._jobs is not None
            self._jobs.put(job)
        return fut

    def call_sync(self, fn: Callable[..., T], *args: Any, timeout: float = DEFAULT_TIMEOUT) -> T:
        """Blocking variant for non-asyncio threads (audio). Inline on the GLib thread itself."""
        if self.in_thread():
            return fn(*args)
        try:
            return self.call(fn, *args).result(timeout)
        except concurrent.futures.TimeoutError as exc:
            raise LoopTimeout(f"GLib call {getattr(fn, '__name__', fn)!r} took over {timeout} s") from exc

    async def run(self, fn: Callable[..., T], *args: Any, timeout: float = DEFAULT_TIMEOUT) -> T:
        """``await glib.run(fn, *args)`` from the core loop."""
        fut = asyncio.wrap_future(self.call(fn, *args))
        try:
            return await asyncio.wait_for(fut, timeout)
        except TimeoutError as exc:
            raise LoopTimeout(f"GLib call {getattr(fn, '__name__', fn)!r} took over {timeout} s") from exc

    async def ping(self, timeout: float = 1.0) -> bool:
        """True when the GLib thread answers in time (the watchdog uses this)."""
        try:
            await self.run(lambda: True, timeout=timeout)
            return True
        except (LoopTimeout, RuntimeError):
            return False

    def stop(self, timeout: float = 2.0) -> None:
        if not self.running:
            return
        if self._glib is not None and self._mainloop is not None:
            self._glib.idle_add(lambda: self._mainloop.quit() and False, priority=self._glib.PRIORITY_DEFAULT)
        elif self._jobs is not None:
            self._jobs.put(None)
        assert self._thread is not None
        self._thread.join(timeout)


class ThreadLoop:
    """A thread with its own asyncio loop (the audio thread, plan 1413).

    ``submit(coro)`` and ``call(fn)`` are thread-safe and return concurrent Futures;
    ``await loop.run(coro)`` from the core loop.
    """

    def __init__(self, name: str) -> None:
        self.name = name
        self.loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> ThreadLoop:
        if self.running:
            return self
        self._thread = threading.Thread(target=self._main, name=self.name, daemon=True)
        self._thread.start()
        self._ready.wait(5)
        return self

    def _main(self) -> None:
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        self.loop.call_soon(self._ready.set)
        try:
            self.loop.run_forever()
        finally:
            pending = asyncio.all_tasks(self.loop)
            for task in pending:
                task.cancel()
            self.loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            self.loop.close()

    def submit(self, coro: Coroutine[Any, Any, T]) -> concurrent.futures.Future[T]:
        if self.loop is None or not self.running:
            coro.close()
            raise RuntimeError(f"thread loop {self.name!r} is not running")
        return asyncio.run_coroutine_threadsafe(coro, self.loop)

    def call(self, fn: Callable[..., T], *args: Any) -> concurrent.futures.Future[T]:
        async def wrapper() -> T:
            return fn(*args)

        return self.submit(wrapper())

    async def run(self, coro: Coroutine[Any, Any, T], timeout: float | None = None) -> T:
        fut = asyncio.wrap_future(self.submit(coro))
        try:
            return await asyncio.wait_for(fut, timeout)
        except TimeoutError as exc:
            raise LoopTimeout(f"{self.name} call took over {timeout} s") from exc

    def stop(self, timeout: float = 2.0) -> None:
        if self.loop is None or not self.running:
            return
        self.loop.call_soon_threadsafe(self.loop.stop)
        assert self._thread is not None
        self._thread.join(timeout)
