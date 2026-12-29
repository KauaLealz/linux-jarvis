"""``DesktopBackend`` (desktop/api.py), registered as the "desktop" slot (K10-K12).

Read: find the window, walk its visible elements on the GLib thread, drop password
values, pass the text through the vault's secret filter, then number it. The last read
of each window is kept: its numbers are what ``act`` uses, until the next read.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime
import json
import logging
import math
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from linux_jarvis import brand, errors
from linux_jarvis.core.events import CancelToken, EventBus, GLibLoop, InputInUse, LoopTimeout, UserTyped
from linux_jarvis.desktop import atspi, classify, forms, image, launch
from linux_jarvis.desktop import strings as _strings  # noqa: F401 - registers the question texts
from linux_jarvis.desktop.act import POLL_SECONDS, WAIT_MAX, Actor, Clipboard, new_password_fields
from linux_jarvis.desktop.api import ActPlan, ActResult, OpenTarget, Snapshot, StepResult, WindowInfo
from linux_jarvis.desktop.apps import AppStore
from linux_jarvis.desktop.model import MAX_TEXT, Element, Listing, changes, header, signature
from linux_jarvis.desktop.portal import RemoteDesktop, Screenshot
from linux_jarvis.desktop.windows import Win, Windows
from linux_jarvis.i18n import t
from linux_jarvis.integrations.browser.api import host_of, is_private_window
from linux_jarvis.integrations.vault.api import Credentials, image_must_be_refused
from linux_jarvis.policy.types import AppPermission, Category, strictest

if TYPE_CHECKING:
    from linux_jarvis.tools.backends import Backends

log = logging.getLogger(__name__)

CHUNK_SECONDS = 0.1  # one GLib call reads for at most this long ...
CHUNK_TIMEOUT = CHUNK_SECONDS + 0.8 + 0.1  # ... plus one Atspi call that may hang 0.8 s
MAX_LOOP_TIMEOUTS = 3  # plan 2642: three tries, then return what was read
READ_DEADLINE = 5.0
OPEN_TIMEOUT = 15.0  # a new window to appear after open
OPEN_POLL = 0.25
SETTLE_MAX = 3.0  # the new window's tree to stop changing
MIN_ELEMENTS = 3  # Chromium shows 2 elements until its accessibility wakes up
MAX_PINNED = 32  # act plans waiting for policy (a question may stay open for minutes)
TYPING_QUIET = 1.0  # after act, text changes are still ours for this long


class _Seen:
    """What the vault's image check reads of one walked element (``ElementInfo``). Every
    walked element is SHOWING; Atspi attributes are not fetched (one more call each)."""

    def __init__(self, el: Element) -> None:
        self.role = el.raw_role
        self.showing = True
        self.attributes: dict[str, str] = {}


def _password_open(listing: Listing) -> bool:
    """S3: no image while a password field shows (desktop's own check, and the vault's)."""
    return listing.has_password_field() or image_must_be_refused(_Seen(e) for e in listing.elements)


#: Password managers (whole words of the app id or name): a picture of one without a tree
#: could show a password nobody can see in the text.
_PASSWORD_APPS = frozenset({"bitwarden", "keepass", "keepassxc", "keepassx", "1password", "enpass", "lastpass",
                            "dashlane", "protonpass", "nordpass", "seahorse", "kwalletmanager"})  # fmt: skip


def _may_show_passwords(win: Win) -> bool:
    """S3 without a tree: no password field can be seen, so browsers and password
    managers (where sign-in forms live) get no picture; other apps do (C4)."""
    name = f"{win.info.app} {win.label}"
    # shortcut: the browser api has no is_browser yet (asked in requests/policy.md); a
    # "private browsing" name marks a window private exactly when the app is a browser.
    words = set(name.lower().replace(".", " ").replace("-", " ").split())
    return is_private_window(name, "private browsing") or bool(words & _PASSWORD_APPS)


def _proactive() -> bool:
    """The current tool call is the proactive look (watch). Its reads must not replace the
    numbers Claude got from its own look."""
    from linux_jarvis.tools import runtime  # the request lives in the tools' context

    try:
        req = runtime.request()
    except errors.JarvisError:
        return False
    return bool(req is not None and req.proactive)


def _plan_key(window: WindowInfo, steps: Sequence[Mapping[str, Any]]) -> tuple[str, str]:
    return window.id, json.dumps(list(steps), sort_keys=True, default=str)


def _refuse_terminal() -> errors.JarvisError:
    return errors.JarvisError(
        "act does not click or type in terminal windows", "Use run or terminal for commands.", code="terminal"
    )


class DesktopImpl:
    def __init__(
        self,
        *,
        glib: GLibLoop,
        backends: Backends,
        windows: Windows,
        store: AppStore,
        outputs_dir: Path,
        portal: RemoteDesktop | None = None,
        screenshot: Screenshot | None = None,
        tree: Any = atspi,
        clipboard: Clipboard | None = None,
        bus: EventBus | None = None,
    ) -> None:
        self.glib = glib
        self.bus = bus
        self.backends = backends
        self.windows = windows
        self.store = store
        self.outputs_dir = outputs_dir
        self.portal = portal
        self.screenshot = screenshot
        self.tree = tree
        self.actor = Actor(glib, tree, portal, windows.wc, clipboard, front=windows.in_front, on_input=self._input)
        #: Text changes before this moment are ours (act fills), not the user typing.
        self.typing_quiet_until = 0.0
        self.lists: dict[str, Listing] = {}
        #: What plan_act classified, per (window, steps): act runs on exactly that list,
        #: so the element policy approved is the element act touches.
        self._pinned: dict[tuple[str, str], tuple[Listing, tuple[Category, ...]]] = {}
        self.shots: dict[str, image.Shot] = {}
        self.timings: list[tuple[str, float]] = []  # (what, seconds) of recent reads, for evidence

    def _input(self, active: bool) -> None:
        if self.bus is not None:
            self.bus.post(InputInUse(active=active))

    def user_typed(self) -> None:
        """From the accessibility events (GLib thread): the user typed, unless act did."""
        if self.bus is not None and time.monotonic() >= self.typing_quiet_until:
            self.bus.post(UserTyped())

    # ------------------------------------------------------------------ windows

    async def _win(self, ref: str | None) -> Win:
        win = await self.windows.resolve(ref)
        self.windows.gate(win)
        return win

    async def _fresh(self, info: WindowInfo) -> Win:
        win = await self.windows.resolve(info.id)
        if win.info.id != info.id:
            raise errors.JarvisError("that window is closed now", "Look again to see what is open.", code="no_window")
        self.windows.gate(win)
        return win

    async def window(self, ref: str | None) -> WindowInfo:
        return (await self._win(ref)).info

    # ------------------------------------------------------------------ read

    async def site_of(self, win: Win) -> str | None:
        """Host of a browser window's tab (lowercase punycode); None for other apps."""
        try:
            url = await self.backends.browser.current_url(win.info)
        except errors.JarvisError:
            return None
        return host_of(url)

    async def read(self, win: Win, *, cancel: CancelToken | None = None) -> Listing:
        if win.frame is None:
            raise errors.JarvisError(
                f"{win.label} does not describe its window to the accessibility tree",
                f"Turn on app accessibility ({brand.SLUG} doctor) and reopen the app, or (not for a browser or a"
                " password manager) use look with image=true and act with at.",
                code="no_tree",
            )
        started = time.perf_counter()
        walker = self.tree.Walker(win.frame.ref)
        timeouts = 0
        deadline = time.monotonic() + READ_DEADLINE
        partial = ""
        while True:
            if cancel is not None:
                cancel.check()
            try:
                if await self.glib.run(walker.step, CHUNK_SECONDS, timeout=CHUNK_TIMEOUT):
                    break
            except LoopTimeout:
                timeouts += 1
                if timeouts >= MAX_LOOP_TIMEOUTS:
                    partial = "the app did not respond"
                    break
            if time.monotonic() > deadline:
                partial = "reading took too long"
                break
        site = await self.site_of(win)
        title = walker.title or win.info.title
        listing = Listing(
            header(win.label, title, site),
            title,
            list(walker.elements),
            list(walker.refs),
            walker.capped,
            walker.partial or partial,
            site,
        )
        self.timings.append((f"read {win.info.app}", time.perf_counter() - started))
        del self.timings[:-50]
        return listing

    def _redact(self, text: str) -> str:
        """The vault's filter (fails closed while the vault is not built)."""
        return self.backends.secrets.redact(text)

    async def look(self, window: WindowInfo, *, find: str | None, image: bool, cancel: CancelToken) -> Snapshot:
        win = await self._fresh(window)
        if win.info.private:
            raise errors.JarvisError("private browser windows are never read", "Tell the user.", code="private")
        if win.frame is None and image:
            # C4: an app that only shows as an image. The list is empty, so act takes only `at`.
            listing = Listing(header(win.label, win.info.title), win.info.title)
            path = await self._image(win, listing)
            if not _proactive():
                self.lists[win.info.id] = listing
            note = f"({win.label} has no accessibility tree: use the image, and act with at [x, y] on it)"
            return Snapshot(win.info, self._redact(f"{listing.header}\n{note}"), 0, 0, path)
        listing = await self.read(win, cancel=cancel)
        if not _proactive():
            self.lists[win.info.id] = listing
        text, count, more = listing.render(find)
        text = self._redact(text)
        path = await self._image(win, listing) if image else None
        return Snapshot(win.info, text, count, more, path)

    # ------------------------------------------------------------------ image (K11, S3)

    async def _image(self, win: Win, listing: Listing) -> str:
        if win.rect is None:
            raise image.refused(
                "the window's place on screen is unknown, so the picture cannot be cut to it",
                f"Turn on the Window Calls extension ({brand.SLUG} doctor), or read the window as text.",
            )
        if win.frame is None and _may_show_passwords(win):
            raise image.refused(
                f"{win.label} does not describe its window to the accessibility tree, so an open password field"
                " could not be seen; no picture is taken of a browser or a password manager",
                f"Turn on app accessibility ({brand.SLUG} doctor) and reopen the app.",
            )
        if _password_open(listing):
            raise image.refused(
                "a password field is open in this window, so no picture is taken",
                "Read the window as text, or finish the sign-in first.",
            )
        for other in self.windows.last:
            if other.info.id == win.info.id or other.rect is None or other.minimized:
                continue
            if not image.intersects(other.rect, win.rect):
                continue
            perm = self.store.permission(other.info.app)
            if perm is AppPermission.BLOCKED or other.info.private or other.info.app in self.windows.pending:
                raise image.refused(
                    f"{other.label} overlaps this window and may not be seen",
                    "Ask the user to move or minimize it, then try again.",
                )
            if other.frame is None and _may_show_passwords(other):
                raise image.refused(
                    f"{other.label} overlaps this window and a password field in it could not be seen",
                    "Ask the user to move or minimize it, then try again.",
                )
            if other.frame is not None and _password_open(await self.read(other)):
                raise image.refused(
                    f"a password field is open in {other.label}, on top of this window",
                    "Ask the user to close it or move it away.",
                )
        if self.screenshot is None or not await self.screenshot.available():
            raise image.refused("the screen capture portal is not available", "Read the window as text instead.")
        source = await self.screenshot.capture()
        try:
            path, scale = await self.glib.run(image.crop, source, win.rect, self.outputs_dir, timeout=3.0)
        finally:
            image.remove_capture(source)
        self.shots[win.info.id] = image.Shot(path, win.rect, scale)
        return path

    # ------------------------------------------------------------------ open (C2)

    async def resolve_open(self, target: str, app: str | None) -> OpenTarget:
        spec = await self.glib.run(launch.resolve, target, app, timeout=3.0)
        return spec.target

    async def open(self, target: OpenTarget, *, cancel: CancelToken) -> Snapshot:
        spec = await self.glib.run(launch.spec_of, target, timeout=3.0)
        before = {w.info.id: w.info.title for w in await self.windows.list()}
        pid = await launch.launch(spec)
        win = await self._wait_window(spec, pid, before, cancel)
        if self.windows.hold(win):
            text = (
                f"window: {win.label} | {win.info.title}\n({win.label} is new: nothing in it is read until the user "
                "answers the notification about it)"
            )
            return Snapshot(win.info, text, 0, 0)
        if win.info.private:
            return Snapshot(win.info, f"window: {win.label} (private window: never read)", 0, 0)
        listing = await self._settle_open(win, cancel)
        self.lists[win.info.id] = listing
        text, count, more = listing.render()
        if len(listing.elements) < MIN_ELEMENTS:
            text += (
                f"\n({win.label} was already running without accessibility: close all its windows, then open it again)"
                if launch.CHROMIUM_FLAG in spec.argv
                else "\n(the app shows almost nothing to the accessibility tree; it may need app accessibility on)"
            )
        return Snapshot(win.info, self._redact(text), count, more)

    async def _wait_window(
        self, spec: launch.LaunchSpec, pid: int, before: Mapping[str, str], cancel: CancelToken
    ) -> Win:
        loop = asyncio.get_running_loop()
        end = loop.time() + OPEN_TIMEOUT
        app = spec.target.app
        while loop.time() < end:
            cancel.check()
            await asyncio.sleep(OPEN_POLL)
            wins = await self.windows.list()
            for w in wins:
                mine = w.info.app == app or w.info.pid == pid
                if mine and w.info.id not in before:
                    return w
            # A running single-instance app shows the target in an existing window.
            for w in wins:
                if w.info.app == app and w.info.focused and before.get(w.info.id) not in (None, w.info.title):
                    return w
        for w in self.windows.last:
            if w.info.app == app and w.info.focused:
                return w
        raise errors.JarvisError(
            f"{spec.label} did not open a window in {OPEN_TIMEOUT:g} s",
            "Check whether it opened behind other windows, then look again.",
            code="open_timeout",
        )

    async def _settle_open(self, win: Win, cancel: CancelToken) -> Listing:
        """Wait until the window is ready: its tree stops changing (and Chromium woke up)."""
        loop = asyncio.get_running_loop()
        end = loop.time() + SETTLE_MAX
        listing = await self.read(win, cancel=cancel)
        while loop.time() < end:
            await asyncio.sleep(0.15)
            again = await self.read(win, cancel=cancel)
            if signature(again) == signature(listing) and len(again.elements) >= MIN_ELEMENTS:
                return again
            listing = again
        return listing

    # ------------------------------------------------------------------ act (C3, C4)

    async def plan_act(self, window: WindowInfo, steps: Sequence[Mapping[str, Any]]) -> ActPlan:
        listing = self.lists.get(window.id)
        if listing is None:
            raise errors.JarvisError(
                "this window has no numbered list yet", "Call look on it first, then act with its numbers.", code="look"
            )
        if any(s.get("password") == "generate" for s in steps) and not new_password_fields(listing):
            # Fail before the vault saves a password that has nowhere to go.
            raise errors.JarvisError(
                "no password field on this page", "Open the sign-up or change-password form, then look again."
            )
        label = listing.header.removeprefix("window: ").split(" | ")[0]
        classes = classify.classify(listing, steps, app=window.app)
        category = strictest(*(c.category for c in classes)) if classes else Category.READ
        fields: dict[str, str] = {"Window": f"{label} | {window.title}"}
        for c in classes:
            if c.field is not None:
                key, value = c.field
                fields[key if key not in fields else f"{key} ({len(fields)})"] = value[:200]
        clicks = [c.text.removeprefix("click ") for c in classes if c.text.startswith("click ")]
        if clicks:
            fields["Click"] = ", ".join(clicks)
        keys = [c.text.removeprefix("press ") for c in classes if c.text.startswith("press ")]
        if keys:
            fields["Keys"] = ", ".join(keys)
        fields.update(await self._form_fields(listing, steps))
        with contextlib.suppress(errors.JarvisError):  # the question is shown to the user only
            fields = {k: self._redact(v) for k, v in fields.items()}
        per_step = tuple(c.category for c in classes)
        self._pinned[_plan_key(window, steps)] = (listing, per_step)
        while len(self._pinned) > MAX_PINNED:
            del self._pinned[next(iter(self._pinned))]
        return ActPlan(
            category,
            classify.summarize(label, classes),
            fields,
            per_step,
            has_login=any("login" in s for s in steps),
        )

    async def _form_fields(self, listing: Listing, steps: Sequence[Mapping[str, Any]]) -> dict[str, str]:
        """E2/E4: a click on Gmail's Send or Calendar's Save shows what goes (forms.py)."""
        clicks = [classify.to_int(s["click"]) for s in steps if "click" in s]
        if listing.site == forms.GMAIL:
            n = next((c for c in clicks if forms.is_click_on(listing, c, forms.SEND_WORDS)), 0)
            if n:
                unread = {t("desktop.form.check"): t("desktop.form.mail_unread")}
                whole: dict[int, str] = {}
                for k, el in enumerate(listing.elements, start=1):  # the list keeps only a field's start
                    if el.role == "field" and not el.password and len(el.value or "") > MAX_TEXT:
                        try:
                            whole[k] = await self.glib.run(self.tree.read_text, listing.refs[k - 1], timeout=1.0)
                        except Exception:  # a cut text would let a hidden part go unseen
                            return unread
                found = forms.compose(listing, n, lambda k: whole.get(k, listing.elements[k - 1].value or ""))
                return found or unread
        if listing.site == forms.CALENDAR:
            n = next((c for c in clicks if forms.is_click_on(listing, c, forms.SAVE_WORDS)), 0)
            if n:
                found = forms.event(listing, n, datetime.date.today())
                return found or {t("desktop.form.check"): t("desktop.form.event_unread")}
        return {}

    async def act(
        self,
        window: WindowInfo,
        steps: Sequence[Mapping[str, Any]],
        *,
        credentials: Credentials | None,
        cancel: CancelToken,
    ) -> ActResult:
        win = await self._fresh(window)
        if win.info.terminal:
            raise _refuse_terminal()
        if win.info.private:
            raise errors.JarvisError("private browser windows are never used", "Tell the user.", code="private")
        pinned = self._pinned.pop(_plan_key(window, steps), None)
        if pinned is None:
            raise errors.JarvisError(
                "these steps were not checked against the window's list", "Look again, then call act.", code="look"
            )
        before, approved = pinned

        async def reread() -> Listing:
            return await self.read(win, cancel=cancel)

        self.typing_quiet_until = math.inf
        try:
            results, needs_wait = await self.actor.run(
                win,
                before,
                steps,
                credentials=credentials,
                cancel=cancel,
                reread=reread,
                shot=self.shots.get(win.info.id),
                approved=approved,
            )
        finally:  # the app's text events arrive a moment later
            self.typing_quiet_until = time.monotonic() + TYPING_QUIET
        try:
            after = await self._after(win, before, needs_wait, cancel)
        except errors.JarvisError as exc:
            return ActResult(tuple(results), changed=f"the window could not be read again: {exc.what}")
        for n in self.actor.login_fields:  # "responds only that the login was filled" (plan 1032)
            for lst in (before, after):
                if (el := lst.get(n)) is not None and el.role == "field":
                    el.password = True
        changed, reshaped = changes(before, after)
        self.lists[win.info.id] = after
        snapshot = None
        if reshaped:
            text, count, more = after.render()
            snapshot = Snapshot(win.info, self._redact(text), count, more)
        if not changed:
            changed = "nothing visible changed" + (f" in {WAIT_MAX:g} s" if needs_wait else "")
        steps_out = tuple(StepResult(r.index, r.ok, self._redact(r.text)) for r in results)
        return ActResult(steps_out, changed=self._redact(changed), snapshot=snapshot)

    async def _after(self, win: Win, before: Listing, needs_wait: bool, cancel: CancelToken) -> Listing:
        """Plan 1970-1971: check every 50 ms for up to 3 s whether the window changed,
        then re-read it. Fills are already verified, so they skip the wait."""
        try:
            fresh = await self.windows.resolve(win.info.id)
        except errors.JarvisError:
            raise errors.JarvisError("the window closed", "Look at the active window.") from None
        if fresh.info.id != win.info.id:
            raise errors.JarvisError("the window closed", "Look at the active window.")
        win = fresh
        start = signature(before)
        after = await self.read(win, cancel=cancel)
        if not needs_wait:
            return after
        loop = asyncio.get_running_loop()
        end = loop.time() + WAIT_MAX
        while signature(after) == start and loop.time() < end:
            await asyncio.sleep(POLL_SECONDS)
            after = await self.read(win, cancel=cancel)
        if signature(after) != start:  # let it finish changing (one more poll)
            await asyncio.sleep(POLL_SECONDS)
            again = await self.read(win, cancel=cancel)
            after = again
        return after
