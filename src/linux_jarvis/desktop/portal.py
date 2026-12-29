"""Mouse and keyboard through the RemoteDesktop portal, and screen capture (plan 1992-2007).

* The session opens only for the action and closes right after. Its restore token lives
  in the keyring (never in a file); a token works once, so every Start saves the new one.
* ScreenCast sources are selected on the same session: absolute pointer motion needs a
  stream node id (research note section 10).
* Mouse: two moves before a click and 20 ms between press and release; the GNOME
  overview is closed first.
* Keyboard: shortcuts only. Text never goes through keysyms (on a Brazilian layout "^"
  comes out as "~"); fill pastes it instead.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import secrets
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import unquote, urlsplit

from dbus_fast import Message, MessageType, Variant

from linux_jarvis import brand, errors
from linux_jarvis.desktop.bus import DBusError, SessionBus

log = logging.getLogger(__name__)

PORTAL = "org.freedesktop.portal.Desktop"
PORTAL_PATH = "/org/freedesktop/portal/desktop"
RD = "org.freedesktop.portal.RemoteDesktop"
SC = "org.freedesktop.portal.ScreenCast"
SHOT = "org.freedesktop.portal.Screenshot"
REQUEST = "org.freedesktop.portal.Request"
SESSION = "org.freedesktop.portal.Session"

KEYRING_SERVICE = brand.SLUG
KEYRING_TOKEN = "remote-desktop-restore-token"  # noqa: S105 - a keyring entry name, not a secret

#: The first Start shows the system dialog; give the user time to answer it.
START_TIMEOUT = 60.0
PRESS_SECONDS = 0.02  # plan 2000: 20 ms between press and release
BTN_LEFT = 0x110

_MODIFIERS = {
    "ctrl": 0xFFE3,
    "control": 0xFFE3,
    "shift": 0xFFE1,
    "alt": 0xFFE9,
    "super": 0xFFEB,
    "meta": 0xFFEB,
    "win": 0xFFEB,
    "altgr": 0xFE03,
}
_KEYS = {
    "return": 0xFF0D, "enter": 0xFF0D, "kp_enter": 0xFF8D, "tab": 0xFF09, "escape": 0xFF1B, "esc": 0xFF1B,
    "backspace": 0xFF08, "delete": 0xFFFF, "del": 0xFFFF, "insert": 0xFF63, "home": 0xFF50, "end": 0xFF57,
    "left": 0xFF51, "up": 0xFF52, "right": 0xFF53, "down": 0xFF54, "pageup": 0xFF55, "page_up": 0xFF55,
    "pagedown": 0xFF56, "page_down": 0xFF56, "space": 0x20, "menu": 0xFF67, "print": 0xFF61,
    "plus": 0x2B, "minus": 0x2D, "comma": 0x2C, "period": 0x2E, "slash": 0x2F,
}  # fmt: skip
_KEYS.update({f"f{i}": 0xFFBE + i - 1 for i in range(1, 13)})


class KeysError(ValueError):
    pass


#: Keys that type a character when pressed alone (or with shift).
_PRINTABLE_KEYS = frozenset({"space", "plus", "minus", "comma", "period", "slash"})
#: Alt + these belong to GNOME Shell (switch windows, window menu), not to the app.
_SHELL_ALT_KEYS = frozenset({"tab", "escape", "esc", "space", "grave", "`", "print"})


def _shell_combo(mods: set[str], key: str) -> bool:
    """A GNOME Shell shortcut (run dialog, terminal, switcher, lock, screenshot...):
    it reaches outside the window, so act never presses it."""
    mods = {"ctrl" if m == "control" else "super" if m in ("meta", "win") else m for m in mods}
    if "super" in mods or key in ("super", "meta", "win", "print"):
        return True
    if {"ctrl", "alt"} <= mods:  # ctrl+alt+t (terminal), ctrl+alt+delete (log out), ...
        return True
    return "alt" in mods and (key in _SHELL_ALT_KEYS or re.fullmatch(r"f\d{1,2}", key) is not None)


def _printable(mods: set[str], key: str) -> bool:
    return mods <= {"shift"} and ((len(key) == 1 and key.isprintable()) or key in _PRINTABLE_KEYS)


def types_text(text: str) -> bool:
    """The keys contain a chunk that types a character (a single-key app shortcut)."""
    for chunk in text.split():
        parts = [p.lower() for p in re.split(r"(?<!^)\+", chunk) if p]
        if parts and _printable(set(parts[:-1]), parts[-1]):
            return True
    return False


def parse_keys(text: str) -> list[list[int]]:
    """``"ctrl+shift+t Return"`` -> keysym combos. Shortcuts only (plan 1997-1999): text
    never goes through keysyms, so a step may hold one single-key app shortcut (Gmail's
    "c") and nothing else; shift+character is text. GNOME Shell shortcuts are refused."""
    combos: list[list[int]] = []
    chunks = text.split()
    if not chunks:
        raise KeysError("keys is empty")
    if len(chunks) > 10:
        raise KeysError("at most 10 shortcuts per step")
    for chunk in chunks:
        if chunk.endswith("+") and chunk != "+":
            raise KeysError(f"“{chunk}” has no key after the last +")
        parts = [p for p in re.split(r"(?<!^)\+", chunk) if p]
        mods = {p.lower() for p in parts[:-1]}
        key = parts[-1].lower()
        if _shell_combo(mods, key):
            raise KeysError(f"“{chunk}” is a GNOME Shell shortcut and acts outside the window")
        if _printable(mods, key):
            if mods or len(chunks) > 1:
                raise KeysError(f"“{text}” types text, not a shortcut (one single-key shortcut per step)")
            if key in _KEYS:
                combos.append([_KEYS[key]])
            elif key.isascii() and key.isalnum():
                combos.append([ord(key)])
            else:
                raise KeysError(f"“{chunk}” is text, not a shortcut")
            continue
        syms: list[int] = []
        for i, part in enumerate(parts):
            low = part.lower()
            if i < len(parts) - 1:
                if low not in _MODIFIERS:
                    raise KeysError(f"“{part}” is not a modifier (ctrl, shift, alt)")
                syms.append(_MODIFIERS[low])
            elif low in _KEYS:
                syms.append(_KEYS[low])
            elif low in _MODIFIERS:
                syms.append(_MODIFIERS[low])
            elif len(part) == 1 and part.isascii() and part.isprintable():
                syms.append(ord(low))
            else:
                raise KeysError(f"“{chunk}” is text, not a shortcut")
        combos.append(syms)
    return combos


class TokenStore(Protocol):
    async def load(self) -> str | None: ...
    async def save(self, token: str | None) -> None: ...


class KeyringTokens:
    """The restore token in the keyring (Secret Service). keyring is blocking: thread."""

    async def load(self) -> str | None:
        import keyring

        try:
            return await asyncio.to_thread(keyring.get_password, KEYRING_SERVICE, KEYRING_TOKEN)
        except Exception as exc:  # no keyring backend: the dialog shows each time
            log.warning("keyring unavailable: %s", exc)
            return None

    async def save(self, token: str | None) -> None:
        import keyring

        try:
            if token:
                await asyncio.to_thread(keyring.set_password, KEYRING_SERVICE, KEYRING_TOKEN, token)
            else:
                await asyncio.to_thread(keyring.delete_password, KEYRING_SERVICE, KEYRING_TOKEN)
        except Exception as exc:
            log.warning("could not store the portal token: %s", exc)


def not_available(detail: str) -> errors.JarvisError:
    return errors.JarvisError(
        f"mouse and keyboard are not available ({detail})",
        "Use elements with their own actions, or ask the user to allow remote control when the system asks"
        " (jarvis doctor shows it).",
        code="portal",
    )


@dataclass
class Stream:
    node: int
    x: int = 0
    y: int = 0
    width: int = 0
    height: int = 0


class Requester:
    """Calls a portal method that answers through a Request object's Response signal."""

    def __init__(self, bus: SessionBus) -> None:
        self.bus = bus

    async def request(
        self,
        iface: str,
        member: str,
        signature: str,
        body: Callable[[str], list[Any]],
        *,
        timeout: float = 5.0,
        refused: Callable[[str], errors.JarvisError] | None = None,
    ) -> dict[str, Any]:
        bus = await self.bus.get()
        token = f"{brand.SLUG}{secrets.token_hex(6)}"
        sender = (bus.unique_name or "").lstrip(":").replace(".", "_")
        path = f"/org/freedesktop/portal/desktop/request/{sender}/{token}"
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[tuple[int, dict[str, Any]]] = loop.create_future()

        def handler(msg: Message) -> None:
            is_response = msg.message_type == MessageType.SIGNAL and msg.path == path and msg.member == "Response"
            if is_response and not fut.done():
                fut.set_result((int(msg.body[0]), dict(msg.body[1])))

        rule = f"type='signal',interface='{REQUEST}',member='Response',path='{path}'"
        bus.add_message_handler(handler)
        try:
            await self.bus.call(
                "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "AddMatch", "s", [rule]
            )
            await self.bus.call(PORTAL, PORTAL_PATH, iface, member, signature, body(token), timeout=timeout)
            code, results = await asyncio.wait_for(fut, timeout)
        finally:
            bus.remove_message_handler(handler)
            if not fut.done() or fut.cancelled():  # no answer (wait_for cancels fut): take the dialog away
                with contextlib.suppress(Exception):
                    await self.bus.call(PORTAL, path, REQUEST, "Close", timeout=1.0)
            with contextlib.suppress(Exception):
                await self.bus.call(
                    "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "RemoveMatch", "s", [rule]
                )
        if code != 0:
            raise (refused or not_available)("the request was refused" if code == 1 else "the portal failed")
        return {k: (v.value if isinstance(v, Variant) else v) for k, v in results.items()}


class Session:
    """An open RemoteDesktop session. Use through ``RemoteDesktop.session()``."""

    def __init__(self, bus: SessionBus, handle: str, stream: Stream | None) -> None:
        self.bus = bus
        self.handle = handle
        self.stream = stream

    async def _notify(self, member: str, signature: str, *args: Any) -> None:
        await self.bus.call(PORTAL, PORTAL_PATH, RD, member, signature, [self.handle, {}, *args])

    async def key(self, keysym: int, pressed: bool) -> None:
        await self._notify("NotifyKeyboardKeysym", "oa{sv}iu", keysym, 1 if pressed else 0)

    async def combo(self, syms: list[int]) -> None:
        for s in syms:
            await self.key(s, True)
        await asyncio.sleep(PRESS_SECONDS)
        for s in reversed(syms):
            await self.key(s, False)

    async def move(self, x: float, y: float) -> None:
        if self.stream is None:
            raise not_available("no screen stream for the pointer")
        await self._notify(
            "NotifyPointerMotionAbsolute",
            "oa{sv}udd",
            self.stream.node,
            float(x - self.stream.x),
            float(y - self.stream.y),
        )

    async def button(self, pressed: bool, button: int = BTN_LEFT) -> None:
        await self._notify("NotifyPointerButton", "oa{sv}iu", button, 1 if pressed else 0)

    async def click(self, x: float, y: float) -> None:
        await self.move(x - 1, y - 1)  # two moves before the click (plan 2000)
        await self.move(x, y)
        await self.button(True)
        await asyncio.sleep(PRESS_SECONDS)
        await self.button(False)

    async def drag(self, a: tuple[float, float], b: tuple[float, float]) -> None:
        await self.move(a[0] - 1, a[1] - 1)
        await self.move(*a)
        await self.button(True)
        await asyncio.sleep(PRESS_SECONDS)
        mid = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
        await self.move(*mid)
        await self.move(*b)
        await asyncio.sleep(PRESS_SECONDS)
        await self.button(False)

    async def scroll(self, x: float, y: float, steps: int) -> None:
        await self.move(x, y)
        await self._notify("NotifyPointerAxisDiscrete", "oa{sv}ui", 0, steps)

    async def close(self) -> None:
        with contextlib.suppress(Exception):
            await self.bus.call(PORTAL, self.handle, SESSION, "Close")


class RemoteDesktop:
    def __init__(self, bus: SessionBus, tokens: TokenStore | None = None) -> None:
        self.bus = bus
        self.tokens = tokens or KeyringTokens()
        self.req = Requester(bus)
        self._lock = asyncio.Lock()

    async def available(self) -> bool:
        try:
            (xml,) = await self.bus.call(PORTAL, PORTAL_PATH, "org.freedesktop.DBus.Introspectable", "Introspect")
        except (DBusError, OSError, TimeoutError):
            return False
        return RD in str(xml) and SC in str(xml)

    @contextlib.asynccontextmanager
    async def session(self, *, before: Callable[[Session], Awaitable[None]] | None = None) -> AsyncIterator[Session]:
        """Open a session for one action and close it afterwards (plan 2002)."""
        if not await self.available():
            raise not_available("the RemoteDesktop portal is missing")
        async with self._lock:
            session = await self._start()
            try:
                if before is not None:
                    await before(session)
                yield session
            finally:
                await session.close()

    async def _start(self) -> Session:
        created = await self.req.request(
            RD,
            "CreateSession",
            "a{sv}",
            lambda t: [{"handle_token": Variant("s", t), "session_handle_token": Variant("s", t + "s")}],
        )
        handle = str(created.get("session_handle", ""))
        if not handle:
            raise not_available("the portal did not create a session")
        try:
            restore = await self.tokens.load()
            opts: dict[str, Variant] = {"types": Variant("u", 3), "persist_mode": Variant("u", 2)}
            if restore:
                opts["restore_token"] = Variant("s", restore)
            await self.req.request(
                RD, "SelectDevices", "oa{sv}", lambda t: [handle, {"handle_token": Variant("s", t), **opts}]
            )
            await self.req.request(
                SC,
                "SelectSources",
                "oa{sv}",
                lambda t: [handle, {"handle_token": Variant("s", t), "types": Variant("u", 1)}],
            )
            started = await self.req.request(
                RD,
                "Start",
                "osa{sv}",
                lambda t: [handle, "", {"handle_token": Variant("s", t)}],
                timeout=START_TIMEOUT,
            )
            await self.tokens.save(started.get("restore_token"))  # one use only: keep the new one
        except BaseException:  # refused, timed out or cancelled: never leave a session open
            await Session(self.bus, handle, None).close()
            raise
        return Session(self.bus, handle, _first_stream(started.get("streams")))


def _first_stream(streams: Any) -> Stream | None:
    for item in streams or []:
        node, props = item[0], item[1]
        props = {k: (v.value if isinstance(v, Variant) else v) for k, v in dict(props).items()}
        pos = props.get("position") or (0, 0)
        size = props.get("size") or (0, 0)
        return Stream(int(node), int(pos[0]), int(pos[1]), int(size[0]), int(size[1]))
    return None


async def close_overview(bus: SessionBus, session: Session) -> None:
    """Close the GNOME overview before using the mouse (plan 2000): Escape closes it."""
    try:
        (value,) = await bus.call(
            "org.gnome.Shell", "/org/gnome/Shell", "org.freedesktop.DBus.Properties", "Get", "ss",
            ["org.gnome.Shell", "OverviewActive"],
        )  # fmt: skip
    except (DBusError, OSError, TimeoutError):
        return
    if bool(value.value if isinstance(value, Variant) else value):
        await session.combo([_KEYS["escape"]])
        await asyncio.sleep(0.3)


def _shot_refused(detail: str) -> errors.JarvisError:
    return errors.JarvisError(
        f"the screen capture is not available ({detail})", "Read the window as text instead.", code="screenshot"
    )


class Screenshot:
    """Whole-screen capture through the portal, without the dialog (cropped by image.py)."""

    def __init__(self, bus: SessionBus) -> None:
        self.req = Requester(bus)
        self.bus = bus

    async def available(self) -> bool:
        try:
            (xml,) = await self.bus.call(PORTAL, PORTAL_PATH, "org.freedesktop.DBus.Introspectable", "Introspect")
        except (DBusError, OSError, TimeoutError):
            return False
        return SHOT in str(xml)

    async def capture(self) -> str:
        res = await self.req.request(
            SHOT,
            "Screenshot",
            "sa{sv}",
            lambda t: [
                "",
                {"handle_token": Variant("s", t), "interactive": Variant("b", False), "modal": Variant("b", False)},
            ],
            timeout=START_TIMEOUT,
            refused=_shot_refused,
        )
        uri = str(res.get("uri", ""))
        if not uri.startswith("file://"):
            raise errors.JarvisError("the screen capture returned no file", "Try again, or read the window as text.")
        return unquote(urlsplit(uri).path)
