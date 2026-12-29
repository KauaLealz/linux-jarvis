"""The harness as the person who clicks a notification, for the isolated lab only.

Jarvis asks some questions with a notification and buttons: a new app ("Liberar", "Só
quando eu pedir", "Bloquear"), loosening a permission. On a desktop, a click makes the
notification server send ``ActionInvoked(id, key)`` and then ``NotificationClosed(id, 2)``.
The headless lab has nobody to click, so ``NotificationServer`` takes the server's name
(``org.freedesktop.Notifications``) and sends those same two signals when a task says what
the person presses (``Task.notify``, ``Step("click")``). Jarvis's side is untouched: it sees
what a click produces.

It never takes over a running server: the name is asked for without replacing and without
queueing, so on your desktop (GNOME owns the name) it refuses to start. In the lab, put
``tests/tasks/lab`` first in ``XDG_DATA_DIRS`` before the session bus starts: its
``org.gnome.Shell.Notifications.service`` runs ``/bin/true``, so the shell's own
notification service never takes the name (docs/tasks.md).
"""

import asyncio
import threading
import time
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from typing import Annotated, Any

from dbus_fast import NameFlag, RequestNameReply
from dbus_fast.aio import MessageBus
from dbus_fast.annotations import DBusDict, DBusInt32, DBusSignature, DBusStr, DBusUInt32
from dbus_fast.service import ServiceInterface, dbus_method, dbus_signal

from tests.tasks.model import Press, has, plain

NAME = "org.freedesktop.Notifications"
PATH = "/org/freedesktop/Notifications"
DISMISSED = 2  # NotificationClosed reason: dismissed by the user (spec 1.2)
CLOSED_BY_CALL = 3
THINK = 0.5  # seconds before a click: the sender has the notification's id by then


@dataclass
class Shown:
    """One notification as the person saw it, and the button they pressed ("" = none)."""

    id: int
    app: str
    title: str
    body: str
    buttons: dict[str, str]  # action key -> label
    at: float
    pressed: str = ""
    closed: bool = field(default=False)

    def shows(self, words: Iterable[str]) -> bool:
        return has(f"{self.title}\n{self.body}", *words)

    def key_for(self, labels: Iterable[str]) -> str | None:
        wanted = {plain(label) for label in labels}
        return next((k for k, label in self.buttons.items() if plain(label) in wanted), None)


Strings = Annotated[list[str], DBusSignature("as")]
Info = Annotated[list[str], DBusSignature("ssss")]
Pair = Annotated[list[int | str], DBusSignature("us")]
Closed = Annotated[list[int], DBusSignature("uu")]


class _Server(ServiceInterface):
    def __init__(self, owner: "NotificationServer") -> None:
        super().__init__(NAME)
        self.owner = owner
        self.next_id = 0

    @dbus_method()
    def GetCapabilities(self) -> Strings:
        return ["actions", "body", "persistence"]

    @dbus_method()
    def GetServerInformation(self) -> Info:
        return ["linux-jarvis tasks", "linux-jarvis", "1", "1.2"]

    @dbus_method()
    def Notify(
        self,
        app_name: DBusStr,
        replaces_id: DBusUInt32,
        app_icon: DBusStr,
        summary: DBusStr,
        body: DBusStr,
        actions: Strings,
        hints: DBusDict,
        expire_timeout: DBusInt32,
    ) -> DBusUInt32:
        if replaces_id:
            nid = replaces_id
        else:
            self.next_id += 1
            nid = self.next_id
        buttons = dict(zip(actions[::2], actions[1::2], strict=False))
        self.owner._shown(Shown(nid, app_name, summary, body, buttons, time.time()))
        return nid

    @dbus_method()
    def CloseNotification(self, nid: DBusUInt32) -> None:
        self.owner._closed(nid)
        self.NotificationClosed(nid, CLOSED_BY_CALL)

    @dbus_signal()
    def ActionInvoked(self, nid: int, key: str) -> Pair:
        return [nid, key]

    @dbus_signal()
    def NotificationClosed(self, nid: int, reason: int) -> Closed:
        return [nid, reason]


class NotificationServer:
    """``org.freedesktop.Notifications`` on its own thread; presses what the task's rules say."""

    def __init__(self, bus_address: str | None = None) -> None:
        self.bus_address = bus_address
        self.shown: list[Shown] = []
        self.rules: tuple[Press, ...] = ()
        self._lock = threading.Lock()
        self._ready = threading.Event()
        self._error: BaseException | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._server: _Server | None = None
        self._stop: asyncio.Event | None = None
        self._thread = threading.Thread(target=self._main, name="task-notifications", daemon=True)

    # ----------------------------------------------------------------- lifecycle

    def start(self, timeout: float = 10.0) -> "NotificationServer":
        self._thread.start()
        if not self._ready.wait(timeout):
            raise RuntimeError("the notification stand-in did not start")
        if self._error is not None:
            raise RuntimeError(str(self._error)) from self._error
        return self

    def close(self) -> None:
        if self._loop is not None and self._stop is not None:
            self._loop.call_soon_threadsafe(self._stop.set)
        self._thread.join(5)

    def _main(self) -> None:
        try:
            asyncio.run(self._serve())
        except BaseException as exc:  # reported by start()
            self._error = exc
            self._ready.set()

    async def _serve(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._stop = asyncio.Event()
        bus = await MessageBus(bus_address=self.bus_address).connect()
        try:
            self._server = _Server(self)
            bus.export(PATH, self._server)
            reply = await bus.request_name(NAME, NameFlag.DO_NOT_QUEUE)
            if reply is not RequestNameReply.PRIMARY_OWNER:
                raise RuntimeError(
                    f"another notification server owns {NAME} here ({reply.name}): this is a desktop, "
                    "not the lab; --notifications is for the isolated lab only (docs/tasks.md)"
                )
            self._ready.set()
            await self._stop.wait()
        finally:
            bus.disconnect()

    # ----------------------------------------------------------------- the person

    def begin(self, rules: Iterable[Press]) -> None:
        """A new task: forget what was shown, answer only what this task's person would."""
        with self._lock:
            self.shown = []
            self.rules = tuple(rules)

    def log(self) -> list[dict[str, Any]]:
        with self._lock:
            return [asdict(n) for n in self.shown]

    def press_when(self, rule: Press, seconds: float) -> Shown | None:
        """Wait for a notification showing ``rule.words``, press its button; None if none came."""
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            with self._lock:
                found = next((n for n in self.shown if not n.pressed and not n.closed and n.shows(rule.words)), None)
            if found is not None and self._press(found, rule):
                return found
            time.sleep(0.2)
        return None

    def _shown(self, n: Shown) -> None:
        with self._lock:
            self.shown = [s for s in self.shown if s.id != n.id] + [n]
            rule = next((r for r in self.rules if n.shows(r.words)), None)
        if rule is not None and self._loop is not None:
            self._loop.call_later(THINK, self._press, n, rule)

    def _closed(self, nid: int) -> None:
        with self._lock:
            for n in self.shown:
                if n.id == nid:
                    n.closed = True

    def _press(self, n: Shown, rule: Press) -> bool:
        key = n.key_for(rule.button)
        with self._lock:
            if key is None or n.pressed or n.closed or self._loop is None:
                return False
            n.pressed = n.buttons[key]
            n.closed = True
        server = self._server
        assert server is not None

        def click() -> None:  # what the server does on a click: the action, then closed
            server.ActionInvoked(n.id, key)
            server.NotificationClosed(n.id, DISMISSED)

        self._loop.call_soon_threadsafe(click)
        return True
