"""Which windows are open, which app each belongs to, and new-app detection (plan 1958-1962, 1946-1950).

* Window Calls (GNOME extension, D-Bus) gives the window list with focus and geometry when
  it is installed; the accessibility tree's frames are the fallback (the ACTIVE state
  marks the active one). The process id links a window to its app in the tree; Flatpak
  apps report an intermediary's pid, so the title decides then.
* The app id is the ``.desktop`` file id ("org.gnome.Calculator"): from the app's systemd
  scope when it has one, else from the desktop files (``AppResolver.resolve`` has the order).
  An app with no desktop file keeps its own id (GTK 4's GApplication id); an interpreter's
  name ("python3.14") is never an app id.
* GTK 4 apps do not announce window changes, so ``Watcher`` polls the list every 2 s,
  posts ``AppWindowOpened``/``ActiveWindowChanged`` (with the tab's site) and
  ``FullscreenChanged``, and asks once about each new app. It also turns alerts and
  dialogs (``atspi.EventTap``) into ``ScreenError`` for watch.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from linux_jarvis import brand, errors
from linux_jarvis.core.events import (
    ActiveWindowChanged,
    AppWindowOpened,
    EventBus,
    FullscreenChanged,
    GLibLoop,
    LoopTimeout,
    ScreenError,
)
from linux_jarvis.desktop import atspi
from linux_jarvis.desktop.api import WindowInfo
from linux_jarvis.desktop.appid import app_id_from_unit, interpreted_app, is_generic
from linux_jarvis.desktop.apps import AppStore
from linux_jarvis.desktop.bus import DBusError, SessionBus
from linux_jarvis.desktop.launch import app_info_class, desktop_info
from linux_jarvis.desktop.model import fold
from linux_jarvis.integrations.browser.api import is_private_window
from linux_jarvis.policy.types import AppPermission

log = logging.getLogger(__name__)

POLL_SECONDS = 2.0  # plan 2004: GTK 4 apps do not announce window changes
ALERT_REPEAT = 10.0  # the same alert in the same window counts once in this time
#: One GLib job lists every frame; each Atspi call inside is capped at 0.8 s.
LIST_TIMEOUT = 2.0

WC_DEST = "org.gnome.Shell"
WC_PATH = "/org/gnome/Shell/Extensions/Windows"
WC_IFACE = "org.gnome.Shell.Extensions.Windows"

#: Terminal emulators: act refuses clicks and keys there (plan 1913).
TERMINAL_APPS = frozenset(
    {
        "org.gnome.Ptyxis", "org.gnome.Terminal", "org.gnome.Console", "org.gnome.Ptyxis.Devel",
        "kitty", "Alacritty", "com.mitchellh.ghostty", "org.wezfurlong.wezterm", "xterm", "org.kde.konsole",
        "com.gexperts.Tilix", "terminator", "io.elementary.terminal", "foot", "org.codeberg.dnkl.foot",
        "com.raggesilver.BlackBox", "io.github.kovidgoyal.kitty",
    }
)  # fmt: skip


@dataclass(frozen=True)
class AppMeta:
    id: str
    label: str
    terminal: bool = False


@dataclass
class Win:
    """One window: what the tools see (``info``) plus what the backend needs."""

    info: WindowInfo
    label: str  # app display name ("Firefox", "Calculadora")
    frame: atspi.Frame | None = None
    rect: tuple[int, int, int, int] | None = None  # x, y, width, height (Window Calls only)
    minimized: bool = False
    extra: dict[str, Any] = field(default_factory=dict)


# --------------------------------------------------------------------------- app ids


def _cgroup(pid: int) -> str:
    try:
        text = Path(f"/proc/{pid}/cgroup").read_text(encoding="utf-8")
    except OSError:
        return ""
    return text.strip().splitlines()[-1].split(":", 2)[-1] if text.strip() else ""


class AppResolver:
    """Desktop-file id and display name of an app. GLib thread (Gio)."""

    def __init__(self) -> None:
        self._cache: dict[tuple[str, str, str, str], AppMeta] = {}
        self._wm_index: dict[str, str] | None = None

    def _info(self, desktop_id: str) -> Any:
        return desktop_info(desktop_id)

    def _by_wm_class(self, wm_class: str) -> Any:
        from gi.repository import Gio  # type: ignore[import-not-found]

        if self._wm_index is None:
            self._wm_index = {}
            for info in Gio.AppInfo.get_all():
                wm = info.get_startup_wm_class() if hasattr(info, "get_startup_wm_class") else None
                if wm and info.get_id():
                    self._wm_index[wm.lower()] = info.get_id()
        found = self._wm_index.get(wm_class.lower())
        return desktop_info(found) if found else None

    def _search(self, text: str) -> Any:
        for group in app_info_class().search(text):
            for desktop_file in group:
                info = desktop_info(desktop_file)
                if info is not None:
                    return info
        return None

    def resolve(self, *, wm_class: str = "", name: str = "", pid: int | None = None, app_id: str = "") -> AppMeta:
        """The one place an app gets its id (the key of apps.toml), in order: the systemd
        scope, the window's app id / WM_CLASS (Window Calls), the app's own id in the
        accessibility tree (``app_id``), its accessible name, and last the script an
        interpreter runs. A generic interpreter ("python3.14") is never the id."""
        unit = _cgroup(pid) if pid else ""
        key = (wm_class, name, unit, app_id)
        if key in self._cache:
            return self._cache[key]
        info = None
        from_unit = app_id_from_unit(unit) if unit else None
        named = [c for c in (from_unit, wm_class, app_id, name) if c and not is_generic(c)]
        candidates = [x for c in named for x in dict.fromkeys((c, c.lower()))]
        for c in candidates:
            info = self._usable(self._info(c))
            if info is not None:
                break
        if info is None and wm_class and not is_generic(wm_class):
            info = self._usable(self._by_wm_class(wm_class))
        if info is None:
            for c in (wm_class, name):
                if c and not is_generic(c) and (info := self._usable(self._search(c))) is not None:
                    break
        if info is not None:
            found = (info.get_id() or "").removesuffix(".desktop")
            label = info.get_display_name() or info.get_name() or found
            terminal = found in TERMINAL_APPS or "TerminalEmulator" in (info.get_categories() or "")
        else:
            found = named[0] if named else self._script(pid, name)
            label = name if name and not is_generic(name) else found
            terminal = found in TERMINAL_APPS
        meta = AppMeta(found, label, terminal)
        self._cache[key] = meta
        return meta

    @staticmethod
    def _usable(info: Any) -> Any:
        """An interpreter's own desktop file (``python3.14.desktop``) never names an app."""
        return None if info is None or is_generic(info.get_id() or "") else info

    @staticmethod
    def _script(pid: int | None, name: str) -> str:
        """The script an interpreter runs; else the process (``python3-4242``), so the user
        is asked about it on its own and its answer covers no other script."""
        argv: list[str] = []
        if pid:
            with contextlib.suppress(OSError):
                argv = Path(f"/proc/{pid}/cmdline").read_bytes().decode("utf-8", "replace").split("\0")
        found = interpreted_app(argv)
        if found:
            return found
        return f"{name}-{pid or 0}" if name else "unknown"


# --------------------------------------------------------------------------- Window Calls


class WindowCalls:
    """Client of the Window Calls extension (research note section 9)."""

    RECHECK = 30.0

    def __init__(self, bus: SessionBus) -> None:
        self.bus = bus
        self._available: bool | None = None
        self._checked = 0.0

    async def available(self) -> bool:
        loop = asyncio.get_running_loop()
        if self._available is not None and loop.time() - self._checked < self.RECHECK:
            return self._available
        try:
            (xml,) = await self.bus.call(WC_DEST, WC_PATH, "org.freedesktop.DBus.Introspectable", "Introspect")
            self._available = WC_IFACE in str(xml)
        except (DBusError, OSError, TimeoutError, ValueError) as exc:
            log.debug("Window Calls not reachable: %s", exc)
            self._available = False
        self._checked = loop.time()
        return self._available

    async def list(self) -> list[dict[str, Any]]:
        (text,) = await self.bus.call(WC_DEST, WC_PATH, WC_IFACE, "List")
        data = json.loads(text)
        return data if isinstance(data, list) else []

    async def frame_rect(self, win_id: int) -> tuple[int, int, int, int] | None:
        (text,) = await self.bus.call(WC_DEST, WC_PATH, WC_IFACE, "GetFrameRect", "u", [win_id])
        r = json.loads(text)
        return (int(r["x"]), int(r["y"]), int(r["width"]), int(r["height"])) if r else None

    async def activate(self, win_id: int) -> None:
        await self.bus.call(WC_DEST, WC_PATH, WC_IFACE, "Activate", "u", [win_id])


# --------------------------------------------------------------------------- windows


def _private(meta: AppMeta, *names: str) -> bool:
    """Private/incognito browser window (plan 332): the browser module's markers, on the
    title and the frame's accessible name (Chrome may mark only the latter, plan 2001).
    The display name joins the id so a browser with an odd desktop id is still known."""
    return is_private_window(f"{meta.id} {meta.label}", *names)


def _frames_with_apps(resolver: AppResolver) -> list[tuple[atspi.Frame, AppMeta]]:
    return [(f, resolver.resolve(name=f.app_name, pid=f.pid, app_id=f.app_id)) for f in atspi.list_frames()]


def _match_frame(w: dict[str, Any], frames: list[tuple[atspi.Frame, AppMeta]], app: str) -> atspi.Frame | None:
    """The accessibility frame of a Window Calls window. Same process first; else (Flatpak:
    the pid is an intermediary's) the title decides, but only among frames of the same app,
    so another app's tree is never read under this window's app id. None: no tree."""
    title = str(w.get("title") or "")
    pid = w.get("pid")
    same_pid = [f for f, _ in frames if f.pid == pid]
    for f in same_pid:
        if f.title == title:
            return f
    if len(same_pid) == 1:
        return same_pid[0]
    if not title:
        return None
    mine = [f for f, meta in frames if meta.id == app and f.title]
    exact = [f for f in mine if f.title == title]
    if len(exact) == 1:
        return exact[0]
    return next((f for f in mine if title in f.title or f.title in title), None)


class Windows:
    def __init__(
        self,
        glib: GLibLoop,
        bus: SessionBus,
        *,
        list_frames: Callable[..., Any] | None = None,
        wc: WindowCalls | None = None,
        resolver: AppResolver | None = None,
        store: AppStore | None = None,
    ) -> None:
        self.glib = glib
        self.wc = wc or WindowCalls(bus)
        self.resolver = resolver or AppResolver()
        self.store = store
        self._list_frames = list_frames or _frames_with_apps
        self.pending: dict[str, str] = {}  # new apps waiting for the user's answer: id -> label
        self.last: list[Win] = []
        #: False when the last list() failed and its window ids are not the real list (an
        #: app hung the tree with Window Calls off, or Window Calls failed): the poll skips it.
        self.complete = True
        #: Called with a new app's window the first time a tool meets it (the Watcher asks).
        self.on_new: Callable[[Win], None] | None = None

    async def list(self) -> list[Win]:
        frames_failed = False
        try:
            frames = await self.glib.run(self._list_frames, self.resolver, timeout=LIST_TIMEOUT)
        except (LoopTimeout, RuntimeError) as exc:
            log.warning("listing windows in the accessibility tree failed: %s", exc)
            frames = []
            frames_failed = True
        wins: list[Win] = []
        complete = True
        if await self.wc.available():
            try:
                wins = await self._from_window_calls(frames)
            except (DBusError, OSError, TimeoutError, ValueError) as exc:
                log.warning("Window Calls List failed: %s", exc)
                wins = []
                complete = False  # the frames' ids below are not Window Calls' ids
        if not wins:
            wins = [self._from_frame(f, meta) for f, meta in frames]
            complete = complete and not frames_failed
        self.complete = complete
        self.last = wins
        return wins

    def _from_frame(self, f: atspi.Frame, meta: AppMeta) -> Win:
        info = WindowInfo(f.key, meta.id, f.title, f.pid, f.active, _private(meta, f.title), meta.terminal)
        return Win(info, meta.label, f)

    async def _from_window_calls(self, frames: list[tuple[atspi.Frame, AppMeta]]) -> list[Win]:
        out: list[Win] = []
        for w in await self.wc.list():
            if w.get("window_type", 0) not in (0, 3, 4):  # normal, dialog, modal dialog
                continue
            wm_class = str(w.get("wm_class_instance") or w.get("wm_class") or "")
            meta = await self.glib.run(
                lambda w=w, wm_class=wm_class: self.resolver.resolve(wm_class=wm_class, pid=w.get("pid")),
                timeout=LIST_TIMEOUT,
            )
            frame = _match_frame(w, frames, meta.id)
            if frame is not None and frame.pid == w.get("pid") and frame.app_name:
                meta = await self.glib.run(  # same process: its accessible name may name the app better
                    lambda w=w, wm_class=wm_class, frame=frame: self.resolver.resolve(
                        wm_class=wm_class, name=frame.app_name, pid=w.get("pid"), app_id=frame.app_id
                    ),
                    timeout=LIST_TIMEOUT,
                )
            title = str(w.get("title") or "")
            private = _private(meta, title, frame.title if frame is not None else "")
            info = WindowInfo(
                str(w.get("id")), meta.id, title, w.get("pid"), bool(w.get("focus")), private, meta.terminal
            )
            rect = None
            if all(k in w for k in ("x", "y", "width", "height")):
                rect = (int(w["x"]), int(w["y"]), int(w["width"]), int(w["height"]))
            out.append(Win(info, meta.label, frame, rect, minimized=bool(w.get("minimized")), extra=w))
        return out

    async def resolve(self, ref: str | None) -> Win:
        wins = await self.list()
        visible = [w for w in wins if not w.info.private] or wins
        if not wins:
            raise errors.JarvisError("no window is open", "Open the app first with open.", code="no_window")
        if not ref:
            focused = next((w for w in wins if w.info.focused), None)
            if focused is None:
                raise errors.JarvisError(
                    "no window is active right now", "Name the window with a part of its title.", code="no_window"
                )
            return focused
        for w in wins:
            if w.info.id == ref:
                return w
        needle = fold(ref)
        hits = [
            w for w in visible if needle in fold(w.info.title) or needle in fold(w.label) or needle == fold(w.info.app)
        ]
        if not hits:
            titles = "; ".join(f"{w.label}: {w.info.title}" for w in visible[:8])
            raise errors.JarvisError(
                f"no window matches “{ref}” (open: {titles})",
                "Use a part of one of these titles, or open the app first.",
                code="no_window",
            )
        return next((w for w in hits if w.info.focused), hits[0])

    def is_new(self, win: Win) -> bool:
        """The app is not in apps.toml (also when the file does not exist yet: the user left
        the first analysis for later, plan 305), so the user is asked (plan 1946-1950)."""
        if self.store is None or win.info.private or not win.info.app or win.info.app == "unknown":
            return False
        return self.store.permission(win.info.app) is None

    def hold(self, win: Win) -> bool:
        """True while a new app waits for the user's answer; the first time, ask."""
        if win.info.app not in self.pending and not self.is_new(win):
            return False
        if win.info.app not in self.pending:
            self.pending[win.info.app] = win.label
            if self.on_new is not None:
                self.on_new(win)
        return True

    async def in_front(self, win_id: str) -> bool:
        """The window has the keyboard focus now: portal input goes to it and nowhere else."""
        return any(w.info.id == win_id and w.info.focused for w in await self.list())

    def gate(self, win: Win) -> None:
        """Nothing reads or uses a new app's window before the user answers (P4). Checked on
        each tool call, not only on the 2 s poll, so a window that just opened is held too."""
        if self.hold(win):
            label = self.pending[win.info.app]
            raise errors.JarvisError(
                f"{label} is a new app and the user has not answered whether {brand.NAME} may use it",
                "Tell the user to answer the notification (or run jarvis apps), then try again.",
                code="new_app",
            )


# --------------------------------------------------------------------------- new apps


class NewAppAsker(Protocol):
    async def ask(self, app: str, label: str) -> AppPermission | None:
        """Show the urgent question; the user's choice, or None when dismissed."""
        ...


class NotificationAsker:
    """Urgent notification with the three buttons (plan 327-328)."""

    def __init__(self) -> None:
        self._notifier: Any = None
        self._keep: set[asyncio.Future[AppPermission | None]] = set()

    async def ask(self, app: str, label: str) -> AppPermission | None:
        from desktop_notifier import Button, DesktopNotifier, Urgency

        from linux_jarvis.i18n import t

        if self._notifier is None:
            self._notifier = DesktopNotifier(app_name=brand.NAME)
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[AppPermission | None] = loop.create_future()
        self._keep.add(fut)

        def answer(value: AppPermission | None) -> Callable[[], None]:
            def done() -> None:
                if not fut.done():
                    loop.call_soon_threadsafe(lambda: fut.done() or fut.set_result(value))

            return done

        buttons = [
            Button(t("desktop.newapp.allow"), on_pressed=answer(AppPermission.ALLOWED)),
            Button(t("desktop.newapp.on_request"), on_pressed=answer(AppPermission.ON_REQUEST)),
            Button(t("desktop.newapp.block"), on_pressed=answer(AppPermission.BLOCKED)),
        ]
        try:
            await self._notifier.send(
                title=t("desktop.newapp.title", app=label),
                message=t("desktop.newapp.body", app=label),
                urgency=Urgency.Critical,
                buttons=buttons,
                on_dismissed=answer(None),
                timeout=-1,
            )
            return await fut
        finally:
            self._keep.discard(fut)


class Watcher:
    """Polls the window list every 2 s; new windows, focus changes and new apps."""

    def __init__(
        self,
        windows: Windows,
        store: AppStore,
        bus: EventBus,
        asker: NewAppAsker,
        *,
        site: Callable[[Win], Awaitable[str | None]] | None = None,
        redact: Callable[[str], str] | None = None,
    ) -> None:
        self.windows = windows
        windows.store = windows.store or store
        windows.on_new = self._ask
        self.store = store
        self.bus = bus
        self.asker = asker
        self.site = site  # host of a browser window's tab (ActiveWindowChanged.site)
        self.redact = redact  # the vault's secret filter, for alert text
        self.seen: set[str] = set()
        self.active: str | None = None
        self.fullscreen: bool | None = None  # of the active window; None = unknown (no Window Calls)
        self.asked: set[str] = set()
        self._alerts: dict[tuple[str, str], float] = {}
        self._tasks: set[asyncio.Task[None]] = set()

    def _readable(self, win: Win) -> bool:
        """Desktop may read something of this window: not private, not a new app waiting
        for the answer, not blocked (plan 332, 1946-1950)."""
        if win.info.private or win.info.app in self.windows.pending or self.windows.is_new(win):
            return False
        return self.store.permission(win.info.app) is not AppPermission.BLOCKED

    async def poll(self) -> None:
        wins = await self.windows.list()
        if not self.windows.complete:  # a failed listing would make every window "new" next time
            return
        ids = {w.info.id for w in wins}
        for w in wins:
            if w.info.id in self.seen:
                continue
            self.seen.add(w.info.id)
            new = self.windows.is_new(w)
            title = "" if w.info.private else w.info.title  # never leak a private window's title
            self.bus.post(AppWindowOpened(app=w.info.app, title=title, window_id=w.info.id, is_new=new))
            if new:
                self._ask(w)
            elif w.frame is not None and w.frame.role in atspi.ALERT_ROLES and self._readable(w):
                await self._dialog_window(w)
        self.seen &= ids
        focused = next((w for w in wins if w.info.focused), None)
        if focused is not None and focused.info.id != self.active:
            self.active = focused.info.id
            site = None
            if self.site is not None and self._readable(focused):
                try:
                    site = await self.site(focused)
                except Exception as exc:  # the site is extra: the event still goes
                    log.debug("site of the active window unknown: %s", exc)
            self.bus.post(
                ActiveWindowChanged(
                    app=focused.info.app,
                    title="" if focused.info.private else focused.info.title,
                    window_id=focused.info.id,
                    site=site,
                )
            )
        if focused is not None and "fullscreen" in focused.extra:  # Window Calls only
            full = bool(focused.extra["fullscreen"])
            if full != self.fullscreen:
                self.fullscreen = full
                self.bus.post(FullscreenChanged(fullscreen=full, app=focused.info.app))
        for app in list(self.windows.pending):
            if self.store.permission(app) is not None:  # answered elsewhere (jarvis apps)
                self.windows.pending.pop(app, None)

    async def _dialog_window(self, win: Win) -> None:
        """A dialog or alert that is a window of its own (GTK 4 dialogs, zenity)."""
        assert win.frame is not None
        try:
            text = await self.windows.glib.run(atspi.alert_text, win.frame.ref, timeout=LIST_TIMEOUT)
        except Exception as exc:  # a dead or slow app: the next poll will not ask again
            log.debug("dialog text unreadable: %s", exc)
            return
        await self.alert(atspi.AlertSeen(win.frame.pid, win.frame.title, win.frame.role, text), win)

    async def alert(self, seen: atspi.AlertSeen, win: Win | None = None) -> None:
        """An alert or dialog showed in a window: ``ScreenError`` for watch, with the
        window's id so ``look`` reads exactly that window. Private, new and blocked apps
        stay out; the text goes through the secret filter (none when it is not running)."""
        if win is None:
            mine = [w for w in self.windows.last if w.info.pid == seen.pid]
            win = next((w for w in mine if w.info.title == seen.window_title), None) or (mine[0] if mine else None)
        if win is None or not self._readable(win):
            return
        text = ""
        if self.redact is not None:
            try:
                text = self.redact(seen.text)
            except Exception:  # fails closed: no text rather than unfiltered text
                text = ""
        loop = asyncio.get_running_loop()
        key = (win.info.id, text)
        if loop.time() - self._alerts.get(key, -1e9) < ALERT_REPEAT:  # window:create + showing
            return
        self._alerts = {k: v for k, v in self._alerts.items() if loop.time() - v < ALERT_REPEAT}
        self._alerts[key] = loop.time()
        self.bus.post(ScreenError(app=win.info.app, title=win.info.title, text=text, window_id=win.info.id))

    def _ask(self, win: Win) -> None:
        app = win.info.app
        self.windows.pending[app] = win.label
        if app in self.asked:
            return
        self.asked.add(app)
        task = asyncio.create_task(self._question(app, win.label))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _question(self, app: str, label: str) -> None:
        try:
            choice = await self.asker.ask(app, label)
        except Exception:
            log.exception("new-app question for %s failed", app)
            return
        if choice is None:
            return  # dismissed: stays waiting; jarvis apps answers it
        await self.store.set(app, choice)
        self.windows.pending.pop(app, None)
        log.info("new app %s: %s", app, choice.value)

    async def run(self) -> None:
        while True:
            try:
                await self.poll()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("window poll failed")
            await asyncio.sleep(POLL_SECONDS)

    async def stop(self) -> None:
        for task in list(self._tasks):
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
