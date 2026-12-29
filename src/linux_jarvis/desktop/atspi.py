"""The accessibility tree through Atspi (plan 1955-1971, 2008; research note section 8).

Everything here runs on the GLib thread (``await ctx.glib.run(fn, ...)``); Atspi objects
never leave it except as opaque references kept by the backend.

* ``Atspi.set_timeout(800, ...)``: every D-Bus call into an app gives up after 0.8 s, so
  a hung app cannot hold the GNOME loop. A walk runs in short chunks (``Walker.step``);
  after three calls that timed out it stops and keeps what it read (plan 2642).
* A read clears the cache, walks only SHOWING elements and stops at 900.
* Password fields are never read: their value is not even fetched.
* ``EventTap`` listens to typing and to alerts and dialogs that show (watch, plan 2256).
* Interface functions are called unbound (``Atspi.Text.get_text(e, ...)``): the bound
  form resolves to a deprecated method and raises ``TypeError`` (research note).
"""

from __future__ import annotations

import contextlib
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from linux_jarvis.desktop.appid import looks_like_app_id
from linux_jarvis.desktop.model import MAX_TEXT, ROLE_NAMES, WALK_CAP, Element, fold

log = logging.getLogger(__name__)

Atspi: Any = None
GLib: Any = None
try:  # pragma: no cover - depends on the machine
    import gi  # type: ignore[import-not-found]

    gi.require_version("Atspi", "2.0")
    from gi.repository import Atspi as _Atspi  # type: ignore[import-not-found]
    from gi.repository import GLib as _GLib  # type: ignore[import-not-found]

    Atspi, GLib = _Atspi, _GLib
except (ImportError, ValueError):  # pragma: no cover
    pass

#: Per-call limit inside libatspi (ms), and the startup limit.
CALL_TIMEOUT_MS = 800
STARTUP_TIMEOUT_MS = 15000
#: Calls that may time out in one walk before it stops and returns what it has.
MAX_FAILURES = 3
#: Actions tried first, in order (Firefox lists several; plan 2000: check the list first).
CLICK_ACTIONS = ("click", "press", "activate", "toggle", "jump", "open", "select", "expand or contract")
#: Roles whose text content is read (others: name only).
_TEXT_ROLES = frozenset({"field", "text", "heading", "cell", "item", "alert", "link", "combo", "terminal"})
_PASSWORD_WORDS = ("senha", "password", "passphrase")
#: Apps in the tree that are not windows of the user (the shell's own UI).
SKIP_APPS = frozenset(
    {"gnome-shell", "mutter-x11-frames", "ibus-extension-gtk3", "ibus-x11", "xdg-desktop-portal-gnome"}
)
_FRAME_ROLES = frozenset({"frame", "window", "dialog", "alert", "file chooser"})


def available() -> bool:
    return Atspi is not None


def init() -> None:
    """Once, on the GLib thread."""
    if Atspi is None:
        raise RuntimeError("Atspi is not installed (gir1.2-atspi-2.0)")
    Atspi.init()
    Atspi.set_timeout(CALL_TIMEOUT_MS, STARTUP_TIMEOUT_MS)


@dataclass
class Frame:
    """A top-level window as the accessibility tree sees it."""

    key: str  # "a<pid>.<index>": stable while the app runs
    app_name: str
    pid: int
    title: str
    active: bool
    toolkit: str = ""
    ref: Any = field(default=None, repr=False, compare=False)
    role: str = ""  # "frame", "dialog", "alert"...
    #: The app's accessible id when it is an application id (GTK 4 gives its GApplication
    #: id, "org.gnome.TextEditor"); names an app that has no ``.desktop`` file.
    app_id: str = ""


def _timed_out(exc: Exception) -> bool:
    text = str(exc).lower()
    return "timeout" in text or "timed out" in text or "noreply" in text


#: (pid, accessible name) -> the app's accessible id; read once per process.
_APP_IDS: dict[tuple[int, str], str] = {}


def _app_id(app: Any, pid: int, name: str) -> str:
    key = (pid, name)
    if key not in _APP_IDS:
        if len(_APP_IDS) > 256:
            _APP_IDS.clear()
        # A slow app raises GLib.Error here: list_frames skips it, as for any other call.
        raw = app.get_accessible_id() if hasattr(app, "get_accessible_id") else ""
        _APP_IDS[key] = raw if raw and looks_like_app_id(raw) else ""
    return _APP_IDS[key]


def list_frames() -> list[Frame]:
    """Every top-level window of every app in the tree (metadata only)."""
    desk = Atspi.get_desktop(0)
    out: list[Frame] = []
    for i in range(desk.get_child_count()):
        try:
            app = desk.get_child_at_index(i)
            if app is None:
                continue
            name = app.get_name() or ""
            if name in SKIP_APPS:
                continue
            pid = app.get_process_id()
            toolkit = app.get_toolkit_name() or ""
            app_id = _app_id(app, pid, name)
            for k in range(app.get_child_count()):
                win = app.get_child_at_index(k)
                if win is None or (win.get_role_name() or "") not in _FRAME_ROLES:
                    continue
                states = win.get_state_set()
                out.append(
                    Frame(
                        key=f"a{pid}.{k}",
                        app_name=name,
                        pid=pid,
                        title=win.get_name() or "",
                        active=states.contains(Atspi.StateType.ACTIVE),
                        toolkit=toolkit,
                        ref=win,
                        role=win.get_role_name() or "",
                        app_id=app_id,
                    )
                )
        except GLib.Error:
            continue  # dead or slow app: skip it, the next poll tries again
    return out


def describe(obj: Any, states: Any) -> Element:
    """Read one element. Password fields: no value is fetched."""
    raw = obj.get_role_name() or ""
    name = obj.get_name() or ""
    editable = states.contains(Atspi.StateType.EDITABLE)
    role = ROLE_NAMES.get(raw, "")
    if raw == "text" and not editable:
        role = "text"
    if editable and role in ("", "text", "document"):
        role = "field"
    password = raw == "password text" or (editable and any(w in fold(name) for w in _PASSWORD_WORDS))
    el = Element(
        role=role,
        name=name,
        password=password,
        editable=editable,
        multiline=states.contains(Atspi.StateType.MULTI_LINE),
        focused=states.contains(Atspi.StateType.FOCUSED),
        enabled=states.contains(Atspi.StateType.ENABLED) or states.contains(Atspi.StateType.SENSITIVE),
        raw_role=raw,
    )
    if role in ("checkbox", "radio", "toggle"):
        el.checked = states.contains(Atspi.StateType.CHECKED) or states.contains(Atspi.StateType.PRESSED)
    ifaces = set(obj.get_interfaces() or ())
    if "Action" in ifaces:
        n = Atspi.Action.get_n_actions(obj)
        el.actions = tuple((Atspi.Action.get_action_name(obj, i) or "").lower() for i in range(n))
    if password:
        return el
    if "Text" in ifaces and (role in _TEXT_ROLES or not name):
        count = Atspi.Text.get_character_count(obj)
        if count:
            el.value = (Atspi.Text.get_text(obj, 0, min(count, MAX_TEXT + 1)) or "").replace("\ufffc", "")
        elif role == "field":
            el.value = ""
    elif "Value" in ifaces and role in ("slider", "field", "progress"):
        el.value = f"{Atspi.Value.get_current_value(obj):g}"
    elif role == "field":
        el.value = ""
    return el


class Walker:
    """Walk the visible elements of a window in chunks (each ``step`` is one GLib call)."""

    def __init__(self, root: Any, *, cap: int = WALK_CAP) -> None:
        self.cap = cap
        self.elements: list[Element] = []
        self.refs: list[Any] = []
        self.failures = 0
        self.capped = False
        self.partial = ""
        self.title = ""
        self._stack: list[tuple[Any, int]] = []
        self._root = root
        self._started = False

    def _start(self) -> None:
        self._started = True
        root = self._root
        root.clear_cache()
        self.title = root.get_name() or ""
        self._push_children(root, 0)

    def _push_children(self, obj: Any, number: int) -> None:
        n = obj.get_child_count()
        for k in range(n - 1, -1, -1):
            child = obj.get_child_at_index(k)
            if child is not None:
                self._stack.append((child, number))

    def step(self, seconds: float = 0.1) -> bool:
        """Read for up to ``seconds``; True when the walk is over."""
        deadline = time.monotonic() + seconds
        if not self._started:
            try:
                self._start()
            except GLib.Error as exc:
                self.partial = "the app did not respond" if _timed_out(exc) else "the window closed"
                return True
        while self._stack and len(self.elements) < self.cap:
            if time.monotonic() > deadline:
                return False
            obj, parent = self._stack.pop()
            try:
                states = obj.get_state_set()
                if not states.contains(Atspi.StateType.SHOWING):
                    continue
                el = describe(obj, states)
                el.parent = parent
                self.elements.append(el)
                self.refs.append(obj)
                self._push_children(obj, len(self.elements))
            except GLib.Error as exc:
                if _timed_out(exc):
                    self.failures += 1
                    if self.failures >= MAX_FAILURES:
                        self.partial = "the app did not respond"
                        return True
                continue
        self.capped = bool(self._stack) and len(self.elements) >= self.cap
        return True


# --------------------------------------------------------------------------- actions


def action_names(obj: Any) -> list[str]:
    if "Action" not in set(obj.get_interfaces() or ()):
        return []
    return [(Atspi.Action.get_action_name(obj, i) or "").lower() for i in range(Atspi.Action.get_n_actions(obj))]


def do_click(obj: Any) -> str | None:
    """Run the element's own click-like action. Returns its name, or None when it has none."""
    names = action_names(obj)
    if not names:
        return None
    index = next((names.index(a) for a in CLICK_ACTIONS if a in names), 0)
    done = Atspi.Action.do_action(obj, index)
    return (names[index] or "action") if done else None


def do_named(obj: Any, wanted: tuple[str, ...]) -> str | None:
    names = action_names(obj)
    for a in wanted:
        if a in names and Atspi.Action.do_action(obj, names.index(a)):
            return a
    return None


def read_text(obj: Any) -> str:
    if "Text" not in set(obj.get_interfaces() or ()):
        return obj.get_name() or ""
    return Atspi.Text.get_text(obj, 0, -1) or ""


def set_text(obj: Any, text: str) -> bool:
    """Replace the field's text directly. Chromium does not take ``set_text_contents``,
    so delete + insert is the second try (insert's length is in UTF-8 bytes)."""
    ifaces = set(obj.get_interfaces() or ())
    if "EditableText" not in ifaces:
        return False
    if Atspi.EditableText.set_text_contents(obj, text) and read_text(obj) == text:
        return True
    count = Atspi.Text.get_character_count(obj) if "Text" in ifaces else 0
    if count:
        Atspi.EditableText.delete_text(obj, 0, count)
    return bool(Atspi.EditableText.insert_text(obj, 0, text, len(text.encode("utf-8"))))


def paste_into(obj: Any) -> bool:
    """Replace the field's text with the clipboard, without the keyboard."""
    if "EditableText" not in set(obj.get_interfaces() or ()):
        return False
    count = Atspi.Text.get_character_count(obj) if "Text" in set(obj.get_interfaces() or ()) else 0
    if count:
        Atspi.EditableText.delete_text(obj, 0, count)
    return bool(Atspi.EditableText.paste_text(obj, 0))


def focus(obj: Any) -> bool:
    if "Component" not in set(obj.get_interfaces() or ()):
        return False
    try:
        return bool(Atspi.Component.grab_focus(obj))
    except GLib.Error:  # GTK 4 text views refuse grab_focus with "atspi_error (1)"
        return False


def scroll_to(obj: Any) -> bool:
    if "Component" not in set(obj.get_interfaces() or ()):
        return False
    return bool(Atspi.Component.scroll_to(obj, Atspi.ScrollType.ANYWHERE))


def extents(obj: Any) -> tuple[int, int, int, int] | None:
    """Element box relative to its window (x, y, width, height)."""
    if "Component" not in set(obj.get_interfaces() or ()):
        return None
    r = Atspi.Component.get_extents(obj, Atspi.CoordType.WINDOW)
    if r.width <= 0 or r.height <= 0:
        return None
    return (r.x, r.y, r.width, r.height)


# --------------------------------------------------------------------------- events

#: Roles of an error box, a dialog or a warning (watch trigger, plan 2256-2257).
ALERT_ROLES = frozenset({"alert", "dialog", "notification"})
TYPING_GAP = 0.5  # at most two "typed" moments a second
#: Time gates checked before any call into an event's source (each call is a D-Bus round
#: trip on the GLib thread, up to 0.8 s when the app hangs): a text-changed source is
#: looked at once per gap, at most this many showing sources a second, and after a call
#: that timed out no source is looked at for a while.
TYPING_CHECK_GAP = 0.1
SHOWING_PER_SECOND = 30
STALL_PAUSE = 2.0
MAX_ALERT_NODES = 30


@dataclass(frozen=True)
class AlertSeen:
    """An alert or dialog that just showed: who shows it, and its text (name and labels)."""

    pid: int
    window_title: str  # accessible name of its top-level window
    role: str
    text: str


def alert_text(obj: Any) -> str:
    """The alert's name and the text of its first labels, at most ``MAX_TEXT`` characters."""
    parts: list[str] = [obj.get_name() or ""]
    stack, seen = [obj], 0
    while stack and seen < MAX_ALERT_NODES and sum(map(len, parts)) < MAX_TEXT:
        node = stack.pop()
        seen += 1
        for k in range(node.get_child_count() - 1, -1, -1):
            child = node.get_child_at_index(k)
            if child is not None:
                stack.append(child)
        if node is obj or (node.get_role_name() or "") not in ("label", "static", "paragraph", "text"):
            continue
        if "Text" in set(node.get_interfaces() or ()):
            parts.append(Atspi.Text.get_text(node, 0, MAX_TEXT) or "")
        else:
            parts.append(node.get_name() or "")
    unique = dict.fromkeys(" ".join(p.split()) for p in parts if p.strip())  # a title repeated by a heading
    return " ".join(unique)[:MAX_TEXT]


def _top_title(obj: Any) -> str:
    node, seen = obj, 0
    while node is not None and seen < 40:
        parent = node.get_parent()
        if parent is None or (parent.get_role_name() or "") == "application":
            return node.get_name() or ""
        node, seen = parent, seen + 1
    return ""


class EventTap:
    """Atspi events turned into moments for the bus (GLib thread): the user typed in a
    focused editable element (the text is never read), and an alert or dialog showed
    inside a window (a web page's alert). A dialog that is its own window (GTK 4) sends
    no such event: the 2 s window poll finds it (``Watcher``).
    The daemon's only text-changed listener: watch uses its ``UserTyped`` (posted by the
    desktop backend) and listens itself only when desktop is not running.
    Callbacks run on the GLib thread: pass thread-safe ones (``bus.post``).

    shortcut: past ``SHOWING_PER_SECOND`` in one second, showing events are dropped
    unread, so an in-page alert inside a big burst (a page rebuilding) can be missed;
    dialogs that are windows still come from the 2 s poll. Evolve with the event's own
    role once libatspi hands it over without a call."""

    EVENTS = ("object:text-changed:insert", "object:state-changed:showing", "window:create")

    def __init__(self, on_typed: Callable[[], None], on_alert: Callable[[AlertSeen], None]) -> None:
        self.on_typed = on_typed
        self.on_alert = on_alert
        self._listener: Any = None
        self._next_typed = 0.0  # monotonic: no text-changed source is looked at before it
        self._second = 0.0  # start of the current second for showing events
        self._showing_checks = 0
        self._paused_until = 0.0

    def start(self) -> None:
        self._listener = Atspi.EventListener.new(self._on_event)
        for name in self.EVENTS:
            self._listener.register(name)

    def stop(self) -> None:
        if self._listener is None:
            return
        for name in self.EVENTS:
            with contextlib.suppress(Exception):
                self._listener.deregister(name)
        self._listener = None

    def _on_event(self, event: Any) -> None:
        now = time.monotonic()
        if now < self._paused_until:
            return
        try:
            kind = event.type or ""
            if kind.startswith("object:text-changed:insert"):
                if now < self._next_typed:
                    return
                self._next_typed = now + TYPING_CHECK_GAP
                self._typed(event.source, now)
            elif kind.startswith("window:create") or event.detail1 == 1:
                if now - self._second >= 1.0:
                    self._second, self._showing_checks = now, 0
                if self._showing_checks >= SHOWING_PER_SECOND:
                    return
                self._showing_checks += 1
                self._showing(event.source)
        except Exception as exc:  # a dead app, a timeout: never break the GLib loop
            if _timed_out(exc):
                self._paused_until = time.monotonic() + STALL_PAUSE
            log.debug("accessibility event dropped: %s", exc)

    def _typed(self, source: Any, now: float) -> None:
        states = source.get_state_set()
        if states.contains(Atspi.StateType.FOCUSED) and states.contains(Atspi.StateType.EDITABLE):
            self._next_typed = now + TYPING_GAP
            self.on_typed()

    def _showing(self, source: Any) -> None:
        role = source.get_role_name() or ""
        if role not in ALERT_ROLES:
            return
        app = source.get_application()
        if app is None or (app.get_name() or "") in SKIP_APPS:
            return
        self.on_alert(AlertSeen(source.get_process_id(), _top_title(source), role, alert_text(source)))
