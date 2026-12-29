"""Running ``act`` steps on a window (plan 1812-1821, 1966-1971, 1997-2003).

The ladder for each step: the element's own action first (checking its action list),
then focus + paste (the clipboard is saved and restored), then mouse and keyboard
through the portal, and last a click by position on an image (``at``). Text never goes
through simulated keys. A fill is verified by reading the field back. ``act`` stops at
the first failing step.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import shutil
import unicodedata
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any

from linux_jarvis import errors
from linux_jarvis.core.events import CancelToken, GLibLoop, LoopTimeout
from linux_jarvis.desktop import classify
from linux_jarvis.desktop.api import StepResult
from linux_jarvis.desktop.image import Shot
from linux_jarvis.desktop.model import Element, Listing, fold
from linux_jarvis.desktop.portal import KeysError, RemoteDesktop, Session, close_overview, parse_keys, types_text
from linux_jarvis.desktop.windows import Win, WindowCalls
from linux_jarvis.integrations.vault.api import Credentials
from linux_jarvis.policy.types import Category, strictest

log = logging.getLogger(__name__)

POLL_SECONDS = 0.05  # plan 1970: check every 50 ms
WAIT_MAX = 3.0  # ... for up to 3 s
WAIT_STEP_MAX = 30.0  # an explicit {"wait": n}
CALL_TIMEOUT = 0.8
_USER_WORDS = ("usuario", "user", "e-mail", "email", "login", "conta", "account", "cpf", "telefone", "phone")
#: A password field that asks for the password in use, not the new one (change-password forms).
_CURRENT_WORDS = ("atual", "antiga", "current", "old")


def new_password_fields(listing: Listing) -> list[int]:
    """Indexes of the password fields a generated password goes into: the new one and its
    confirmation, never the "current password" field of a change-password form."""
    return [
        i
        for i, e in enumerate(listing.elements)
        if e.password and not any(w in fold(e.name).split() for w in _CURRENT_WORDS)
    ]


def same_text(a: str, b: str) -> bool:
    def norm(s: str) -> str:
        return unicodedata.normalize("NFC", s.replace("\r\n", "\n")).strip()

    return norm(a) == norm(b)


class Clipboard:
    """Save, set and restore the clipboard (wl-clipboard). Plan 2002: "guardar antes de
    colar e devolver depois". shortcut: text only; images or files on the clipboard are
    not restored. Evolve with the portal's Clipboard interface."""

    async def _run(self, *argv: str, data: bytes | None = None) -> tuple[int, bytes]:
        if shutil.which(argv[0]) is None:
            return 127, b""
        proc = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.PIPE if data is not None else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            out, _ = await asyncio.wait_for(proc.communicate(data), 2.0)
        except TimeoutError:
            proc.kill()
            return 124, b""
        return proc.returncode or 0, out

    async def save(self) -> bytes | None:
        code, out = await self._run("wl-paste", "--no-newline", "--type", "text/plain;charset=utf-8")
        return out if code == 0 else None

    async def set(self, text: str) -> bool:
        code, _ = await self._run("wl-copy", "--type", "text/plain;charset=utf-8", data=text.encode())
        return code == 0

    async def restore(self, saved: bytes | None) -> None:
        if saved is None:
            await self._run("wl-copy", "--clear")
        else:
            await self._run("wl-copy", "--type", "text/plain;charset=utf-8", data=saved)


class StepFailed(Exception):
    def __init__(self, text: str) -> None:
        super().__init__(text)
        self.text = text


class Actor:
    def __init__(
        self,
        glib: GLibLoop,
        tree: Any,
        portal: RemoteDesktop | None,
        wc: WindowCalls | None,
        clipboard: Clipboard | None = None,
        *,
        front: Callable[[str], Awaitable[bool]] | None = None,
        on_input: Callable[[bool], None] | None = None,
    ) -> None:
        self.glib = glib
        self.tree = tree
        self.portal = portal
        self.wc = wc
        self.clipboard = clipboard or Clipboard()
        self.front = front  # is this window focused now? (None: unknown, so no portal input)
        self.login_fields: set[int] = set()  # numbers a login step filled in the last run
        #: Told True when the portal's mouse and keyboard start, False when they stop (tray, plan 1119).
        self.on_input = on_input

    async def _g(self, fn: Callable[..., Any], *args: Any, timeout: float = CALL_TIMEOUT) -> Any:
        return await self.glib.run(fn, *args, timeout=timeout)

    async def run(
        self,
        win: Win,
        listing: Listing,
        steps: Sequence[Mapping[str, Any]],
        *,
        credentials: Credentials | None,
        cancel: CancelToken,
        reread: Callable[[], Awaitable[Listing]],
        shot: Shot | None,
        approved: Sequence[Category] = (),
    ) -> tuple[list[StepResult], bool]:
        """Run the steps; stop at the first failure. Returns the results and whether a
        step acted in a way that needs the "did it change?" wait. ``approved``: the
        category policy allowed for each step (a keys step is checked again against the
        element that has the focus when it runs)."""
        results: list[StepResult] = []
        needs_wait = False
        self.login_fields = set()
        async with contextlib.AsyncExitStack() as stack:
            session: Session | None = None

            async def input_session() -> Session:
                nonlocal session
                if session is None:
                    if self.portal is None:
                        raise StepFailed("mouse and keyboard are not available (no portal)")
                    try:
                        session = await stack.enter_async_context(self.portal.session(before=self._prepare(win)))
                    except errors.JarvisError as exc:
                        raise StepFailed(f"{exc.what}. {exc.fix}") from exc
                    if self.on_input is not None:  # until the session closes (the stack unwinds)
                        self.on_input(True)
                        stack.callback(self.on_input, False)
                # Portal input goes to whatever window has the focus: check it is this one,
                # before every click and every shortcut (not a terminal, not another app).
                if self.front is None or not await self.front(win.info.id):
                    raise StepFailed(
                        f"{win.label} is not the window in front, so mouse and keyboard would go elsewhere;"
                        " ask the user to bring it to the front (or turn on Window Calls), then retry"
                    )
                return session

            for i, step in enumerate(steps):
                cancel.check()
                allowed = approved[i] if i < len(approved) else Category.EDIT
                try:
                    text, waits = await self._step(
                        win, listing, step, credentials, input_session, reread, shot, cancel, allowed
                    )
                except StepFailed as exc:
                    results.append(StepResult(i, False, exc.text))
                    break
                except errors.JarvisError as exc:
                    results.append(StepResult(i, False, f"{exc.what}. {exc.fix}"))
                    break
                results.append(StepResult(i, True, text))
                needs_wait = needs_wait or waits
        return results, needs_wait

    def _prepare(self, win: Win) -> Callable[[Session], Awaitable[None]]:
        async def before(session: Session) -> None:
            if self.portal is not None:
                await close_overview(self.portal.bus, session)
            if self.wc is not None and win.info.id.isdigit() and await self.wc.available():
                await self.wc.activate(int(win.info.id))  # keys and clicks go to the focused window
                await asyncio.sleep(0.1)

        return before

    def _element(self, listing: Listing, value: Any) -> tuple[int, Element, Any]:
        try:
            n = int(value)
        except (TypeError, ValueError) as exc:
            raise StepFailed(f"“{value}” is not an element number") from exc
        el = listing.get(n)
        if el is None:
            raise StepFailed(f"there is no element [{n}] in the last read; look again for new numbers")
        if classify.in_terminal(listing, n):
            raise StepFailed(f"[{n}] is in a terminal: act never clicks or types there; use run or terminal")
        return n, el, listing.refs[n - 1]

    async def _center(self, win: Win, ref: Any, n: int) -> tuple[float, float]:
        box = await self._g(self.tree.extents, ref)
        if box is None or win.rect is None:
            raise StepFailed(
                f"[{n}] has no position on screen"
                + ("" if win.rect is not None else " (Window Calls is off, so the window's place is unknown)")
            )
        x, y, w, h = box
        return (win.rect[0] + x + w / 2, win.rect[1] + y + h / 2)

    async def _step(
        self,
        win: Win,
        listing: Listing,
        step: Mapping[str, Any],
        credentials: Credentials | None,
        input_session: Callable[[], Awaitable[Session]],
        reread: Callable[[], Awaitable[Listing]],
        shot: Shot | None,
        cancel: CancelToken,
        allowed: Category,
    ) -> tuple[str, bool]:
        if "click" in step:
            n, el, ref = self._element(listing, step["click"])
            if not el.enabled:
                raise StepFailed(f"[{n}] {el.role} “{el.name}” is disabled")
            done = await self._g(self.tree.do_click, ref)
            if done:
                return f"clicked [{n}] “{el.name}” ({done})", True
            x, y = await self._center(win, ref, n)
            await (await input_session()).click(x, y)
            return f"clicked [{n}] “{el.name}” with the mouse", True
        if "fill" in step:
            n, el, ref = self._element(listing, step["fill"])
            return await self._fill(win, n, el, ref, str(step.get("text", "")), input_session), False
        if "keys" in step:
            return await self._keys(win, str(step["keys"]), input_session, reread, allowed), True
        if "scroll" in step:
            n, el, ref = self._element(listing, step["scroll"])
            if el.raw_role not in classify.SCROLLERS and await self._g(self.tree.scroll_to, ref):
                return f"scrolled [{n}] into view", True
            x, y = await self._center(win, ref, n)
            await (await input_session()).scroll(x, y, 5)
            return f"scrolled [{n}] down", True
        if "drag" in step:
            n, _el, ref = self._element(listing, step["drag"])
            m, _el2, ref2 = self._element(listing, step.get("to"))
            a = await self._center(win, ref, n)
            b = await self._center(win, ref2, m)
            await (await input_session()).drag(a, b)
            return f"dragged [{n}] to [{m}]", True
        if "wait" in step:
            return await self._wait(listing, step["wait"], reread, cancel), False
        if "login" in step:
            return await self._login(listing, credentials), False
        if step.get("password") == "generate":
            return await self._new_password(listing, credentials), False
        if "at" in step:
            return await self._at(step["at"], shot, input_session), True
        raise StepFailed("unknown step")

    async def _fill(
        self, win: Win, n: int, el: Element, ref: Any, text: str, input_session: Callable[[], Awaitable[Session]]
    ) -> str:
        if el.password or classify.is_secret_field(el):
            raise StepFailed(f"[{n}] is a password or code field: only the user (or a login step) fills it")
        if not (el.editable or el.role == "field"):
            raise StepFailed(f"[{n}] {el.role} “{el.name}” is not a text field")
        label = el.name.strip() or f"field {n}"
        shown = text if len(text) <= 60 else text[:59] + "…"
        # 1. Direct: the field's own editable text (some apps apply it a moment later).
        if await self._g(self.tree.set_text, ref, text) and await self._shows(ref, text):
            with contextlib.suppress(errors.JarvisError, LoopTimeout):  # so a following Enter goes there
                await self._g(self.tree.focus, ref)
            return f'filled [{n}] “{label}” with "{shown}" (checked)'
        # 2. Focus + paste, keeping the user's clipboard.
        saved = await self.clipboard.save()
        try:
            if not await self.clipboard.set(text):
                raise StepFailed(f"[{n}] did not take the text directly, and the clipboard is not available")
            pasted = await self._g(self.tree.paste_into, ref)
            if not pasted:
                await self._g(self.tree.focus, ref)
                await (await input_session()).combo(parse_keys("ctrl+a")[0])
                await (await input_session()).combo(parse_keys("ctrl+v")[0])
            await asyncio.sleep(0.1)
            got = await self._g(self.tree.read_text, ref)
        finally:
            await self.clipboard.restore(saved)
        if not same_text(got, text):
            raise StepFailed(f'[{n}] “{label}” shows "{got[:60]}" instead of the text')
        return f'filled [{n}] “{label}” with "{shown}" (pasted, checked)'

    async def _shows(self, ref: Any, text: str, seconds: float = 0.3) -> bool:
        loop = asyncio.get_running_loop()
        end = loop.time() + seconds
        while True:
            if same_text(await self._g(self.tree.read_text, ref), text):
                return True
            if loop.time() >= end:
                return False
            await asyncio.sleep(POLL_SECONDS)

    async def _keys(
        self,
        win: Win,
        keys: str,
        input_session: Callable[[], Awaitable[Session]],
        reread: Callable[[], Awaitable[Listing]],
        allowed: Category,
    ) -> str:
        try:
            combos = parse_keys(keys)
        except KeysError as exc:
            raise StepFailed(f"{exc}; keys is only for shortcuts, use fill for text") from exc
        # Keys go to the element that has the focus now: read it, and check it again
        # against what the user allowed (it may have moved since the list was read).
        live = await reread()
        n, target = classify.focus_of(live)
        if target is not None:
            if classify.in_terminal(live, n):
                raise StepFailed("the focus is in a terminal: act never types there; use run or terminal")
            if classify.is_secret_field(target):
                raise StepFailed(
                    f"the focus is on [{n}] “{target.name}”, a password or code field: only the user types there"
                )
            if types_text(keys) and classify.is_text_field(target):
                raise StepFailed(f"the focus is on the text field [{n}] “{target.name}”: use fill for text")
        elif types_text(keys):  # in doubt, the stricter: the key could land in a text field
            raise StepFailed(
                f"no element of the window reports the focus, so “{keys}” could type text;"
                " click the element first, or use fill for text"
            )
        now = classify.keys_category(keys, target, app=win.info.app)
        if strictest(now, allowed) is not allowed:
            where = f"[{n}] “{target.name}”" if target is not None else "no known element"
            raise StepFailed(
                f"the focus is on {where} now, so {keys} counts as {now.value}, more than the user allowed"
                f" ({allowed.value}); look again and repeat the step"
            )
        folded = fold(keys).strip()
        # Enter in a field is its own "activate" action: no portal needed.
        is_enter = folded in ("return", "enter") and target is not None and target.role == "field"
        if is_enter and await self._g(self.tree.do_named, live.refs[n - 1], ("activate",)):
            return f"pressed {keys} in [{n}]"
        for combo in combos:
            await (await input_session()).combo(combo)
        return f"pressed {keys}"

    async def _wait(
        self, listing: Listing, value: Any, reread: Callable[[], Awaitable[Listing]], cancel: CancelToken
    ) -> str:
        try:
            seconds = min(max(float(value), 0.0), WAIT_STEP_MAX)
        except (TypeError, ValueError) as exc:
            raise StepFailed(f"“{value}” is not a number of seconds") from exc
        from linux_jarvis.desktop.model import signature

        start = signature(listing)
        loop = asyncio.get_running_loop()
        end = loop.time() + seconds
        while loop.time() < end:
            cancel.check()
            await asyncio.sleep(POLL_SECONDS)
            now = await reread()
            if signature(now) != start:
                return f"the window changed after {seconds - (end - loop.time()):.1f} s"
        return f"waited {seconds:g} s; nothing changed"

    async def _login(self, listing: Listing, credentials: Credentials | None) -> str:
        if credentials is None:
            raise StepFailed("no saved login was given for this site")
        pw_index = next((i for i, e in enumerate(listing.elements) if e.password), None)
        if pw_index is None:
            raise StepFailed("no password field on this page")
        user_index = None
        for i in range(pw_index - 1, max(-1, pw_index - 40), -1):
            e = listing.elements[i]
            if e.role == "field" and not e.password and (e.editable or any(w in fold(e.name) for w in _USER_WORDS)):
                user_index = i
                break
        self.login_fields = {pw_index + 1} | ({user_index + 1} if user_index is not None else set())
        if user_index is not None and credentials.username:
            ref = listing.refs[user_index]
            if not await self._g(self.tree.set_text, ref, credentials.username):
                raise StepFailed("the user name field did not accept the text; ask the user to sign in themselves")
        # The password goes straight into the field: never the clipboard, never keys.
        secret = credentials.password.decode("utf-8")
        try:
            ok = await self._g(self.tree.set_text, listing.refs[pw_index], secret)
        finally:
            del secret
        if not ok:
            raise StepFailed("the password field did not accept the text; ask the user to sign in themselves")
        return "login filled"  # never the user name, the item or any value

    async def _new_password(self, listing: Listing, credentials: Credentials | None) -> str:
        """S2 "generate": the vault already saved the new password; it goes straight into
        the new and confirm fields (never the clipboard, never keys)."""
        if credentials is None:
            raise StepFailed("no new password was given")
        indexes = new_password_fields(listing)
        if not indexes:
            raise StepFailed("no password field on this page")
        self.login_fields = {i + 1 for i in indexes}
        secret = credentials.password.decode("utf-8")
        try:
            for i in indexes:
                if not await self._g(self.tree.set_text, listing.refs[i], secret):
                    raise StepFailed(
                        "the new password is saved in the vault, but the password field did not accept it;"
                        " ask the user to copy it from the vault"
                    )
        finally:
            del secret
        return "new password filled and saved in the vault"  # never the password

    async def _at(self, value: Any, shot: Shot | None, input_session: Callable[[], Awaitable[Session]]) -> str:
        if shot is None:
            raise StepFailed("there is no image of this window; call look with image=true first")
        try:
            x, y = (float(v) for v in value)
        except (TypeError, ValueError) as exc:
            raise StepFailed("at needs [x, y] on the last image") from exc
        sx, sy, w, h = shot.rect
        if not (0 <= x <= w * shot.scale and 0 <= y <= h * shot.scale):
            raise StepFailed(f"[{x:g}, {y:g}] is outside the image ({int(w * shot.scale)}x{int(h * shot.scale)})")
        await (await input_session()).click(sx + x / shot.scale, sy + y / shot.scale)
        return f"clicked at [{x:g}, {y:g}] on the image"
