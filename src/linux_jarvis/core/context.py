"""The context block that goes before each request (plan 1707-1725).

    now: Mon 28 Dec 2026, 14:02 | language: pt | mode: balanced
    active window: Firefox, "Inbox - Gmail"
    memories: Ana Souza, designer, works on the site project
    rules: confirm the recipient's address before any e-mail
    recipes: send-daily-report (worked 4 times)
    app notes: Gmail - open the compose link; send with Ctrl+Enter
    ---
    Manda o relatório de hoje para a Ana.

* Active window: the title always goes, unless the app is blocked. Its text goes only when
  the request points at the screen ("que erro é esse?") or the window is an allowed terminal
  or editor; otherwise Claude asks with ``look``.
* Memory lines (``profile:``, ``memories:``, ``rules:``, ``recipes:``, ``learning:``,
  ``app notes:``) come from ``backends.memory.context_block``, which applies the 1200
  characters of memories itself; the ``rules:`` of ``rules.md`` for the app or site join them.
* Limits: 4000 characters of window text. The rest is one tool away.
* The title goes on one line, at most 200 characters, in quotes. It does not turn the
  external-text mark on (only the window text does): with a browser in front almost all
  the time, the mark would stay on for good (the user's decision).
* While a capture runs, a ``listening to`` line asks for written answers (O7).
* An accepted offer adds one ``accepted offer:`` line.
* A request that repeats a recipe's words exactly runs the recipe first (turn.py); a
  ``recipe:`` line tells Claude what it did.

The block is built in about 0.05 s (plan 1597): every source runs at the same time with a
short timeout, and a source that fails or is slow is left out. Owner: core (K03).
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from linux_jarvis.policy.types import AppPermission, PolicyEngine, PolicyQueries, RequestContext

log = logging.getLogger(__name__)

WINDOW_LIMIT = 4000
TITLE_LIMIT = 200
SOURCE_TIMEOUT = 0.3  # memory search measured at 0.03 s (plan 1598)
WINDOW_TIMEOUT = 1.5  # look: 0.8 s per accessibility call, plus the policy check

_DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")

#: Terminals and editors whose text goes with the request when the app is allowed.
#: shortcut: a fixed list of desktop-file ids; evolve with the desktop module's app kinds.
TERMINALS_EDITORS = frozenset(
    {
        "org.gnome.Ptyxis",
        "org.gnome.Terminal",
        "org.gnome.Console",
        "kitty",
        "Alacritty",
        "com.mitchellh.ghostty",
        "org.wezfurlong.wezterm",
        "code",
        "code-url-handler",
        "codium",
        "org.gnome.TextEditor",
        "org.gnome.gedit",
        "dev.zed.Zed",
        "jetbrains-idea",
        "jetbrains-pycharm",
    }
)


@dataclass(frozen=True)
class ActiveWindow:
    app: str  # desktop-file id
    title: str
    window_id: str = ""
    site: str | None = None  # host of the browser tab, when desktop knows it

    @property
    def display_app(self) -> str:
        """ "org.gnome.Nautilus" -> "Nautilus", "firefox" -> "Firefox".

        shortcut: derived from the desktop-file id; evolve with Gio.DesktopAppInfo names
        read on the GLib thread when the desktop module exposes them."""
        last = self.app.rsplit(".", 1)[-1] if "." in self.app else self.app
        return last[:1].upper() + last[1:] if last else self.app


@dataclass
class ContextParts:
    now: datetime
    language: str
    mode: str | None = None
    window: ActiveWindow | None = None
    window_text: str = ""
    listening: str = ""  # "Firefox (a meeting)" while a capture runs
    memory: str = ""  # memory's context lines (memory applies its own limits)
    rules: str = ""  # rules.md for the app or site (the global part is in the instructions)
    accepted_offer: str | None = None
    recipe: str = ""  # what a recipe run before the prompt did (exact repeat, plan 1635)
    extra: str = ""  # piped input or extra context from the caller
    earlier: str = ""  # summary of the conversation after a reconnect
    timings: dict[str, float] = field(default_factory=dict)


def fmt_now(now: datetime) -> str:
    return f"{_DAYS[now.weekday()]} {now.day} {_MONTHS[now.month - 1]} {now.year}, {now:%H:%M}"


def _cap(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _block(label: str, text: str) -> str:
    text = text.strip()
    if "\n" in text:
        return f"{label}:\n{text}"
    return f"{label}: {text}"


def one_line_title(title: str) -> str:
    """A title on one line (a title with line breaks could pass for context lines)."""
    return _cap(" ".join(title.split()), TITLE_LIMIT)


def memory_lines(memory: str, rules: str) -> list[str]:
    """Memory's lines with the app's ``rules.md`` part joined to its ``rules:`` line (or put
    right after ``profile:``/``memories:`` when memory has no rule for this request)."""
    lines = [line for line in memory.splitlines() if line.strip()]
    rules = rules.strip()
    if not rules:
        return lines
    for i, line in enumerate(lines):
        if line.startswith("rules:"):
            lines[i] = _block("rules", f"{line[len('rules:') :].strip()}\n{rules}")
            return lines
    at = 0
    while at < len(lines) and lines[at].startswith(("profile:", "memories:")):
        at += 1
    lines.insert(at, _block("rules", rules))
    return lines


def render(parts: ContextParts, request: str) -> str:
    head = f"now: {fmt_now(parts.now)} | language: {parts.language}"
    if parts.mode:
        head += f" | mode: {parts.mode}"
    lines = [head]
    if parts.window is not None:
        lines.append(f'active window: {parts.window.display_app}, "{one_line_title(parts.window.title)}"')
    if parts.window_text.strip():
        lines.append(_block("window text", _cap(parts.window_text, WINDOW_LIMIT)))
    if parts.listening:
        lines.append(f"listening to {parts.listening}: answer in writing inside <show>")
    lines += memory_lines(parts.memory, parts.rules)
    if parts.earlier.strip():
        lines.append(_block("earlier in this conversation", parts.earlier))
    if parts.accepted_offer:
        lines.append(f"accepted offer: {' '.join(parts.accepted_offer.split())}")
    if parts.recipe.strip():
        lines.append(_block("recipe", parts.recipe))
    if parts.extra.strip():
        lines.append(_block("input", parts.extra))
    lines.append("---")
    lines.append(request.strip())
    return "\n".join(lines)


# --------------------------------------------------------------------------- gathering


def app_permission(policy: PolicyEngine, app: str | None, site: str | None = None) -> AppPermission | None:
    """What ``app`` (and ``site``) allows. None when policy is not running (the stub is not
    ``PolicyQueries``): the title then stays out, privacy first."""
    if not app or not isinstance(policy, PolicyQueries):
        return None
    try:
        # None: an app not in apps.toml yet is new: not blocked, read only inside a request.
        return policy.app_permission(app, site) or AppPermission.ON_REQUEST
    except Exception:
        log.debug("app_permission failed", exc_info=True)
        return None


def current_mode(policy: PolicyEngine, last_event: str | None) -> str | None:
    return str(policy.mode) if isinstance(policy, PolicyQueries) else last_event


async def _timed[T](name: str, coro: Awaitable[T], timeout: float, timings: dict[str, float]) -> T | None:
    t0 = time.monotonic()
    try:
        return await asyncio.wait_for(coro, timeout)
    except Exception as exc:  # a missing or slow source is left out, never fails the request
        log.debug("context source %s skipped: %s", name, type(exc).__name__)
        return None
    finally:
        timings[name] = round(time.monotonic() - t0, 4)


@dataclass
class Sources:
    """What the gatherer reads. All callables so tests can fake each one."""

    memory: Callable[[str, str | None], Awaitable[str]]  # (request, app id or site) -> lines
    rules: Callable[[str | None, str | None], str]  # (app, site) -> rules.md part
    read_window: Callable[[RequestContext], Awaitable[str | None]]
    policy: Callable[[], PolicyEngine]
    window: Callable[[], ActiveWindow | None]
    mode_event: Callable[[], str | None]
    listening: Callable[[], str] = lambda: ""


async def gather(
    src: Sources,
    req: RequestContext,
    text: str,
    *,
    language: str,
    wants_screen: bool,
    accepted_offer: str | None = None,
    recipe: str = "",
    extra: str = "",
    earlier: str = "",
    now: datetime | None = None,
) -> ContextParts:
    timings: dict[str, float] = {}
    policy = src.policy()
    win = src.window()
    permission = app_permission(policy, win.app, win.site) if win else None
    # Title only when we know the app is not blocked (privacy first when the engine cannot say).
    shown_window = win if win is not None and permission not in (None, AppPermission.BLOCKED) else None
    read_text = shown_window is not None and (
        wants_screen or (shown_window.app in TERMINALS_EDITORS and permission == AppPermission.ALLOWED)
    )

    async def none() -> None:
        return None

    app = shown_window.app if shown_window else None
    site = shown_window.site if shown_window else None
    tasks: list[Awaitable[Any]] = [
        _timed("memory", src.memory(text, site or app), SOURCE_TIMEOUT, timings),
        _timed("window", src.read_window(req), WINDOW_TIMEOUT, timings) if read_text else none(),
    ]
    memory, window_text = await asyncio.gather(*tasks)
    try:
        rules = src.rules(app, site)
    except Exception:
        log.debug("rules skipped", exc_info=True)
        rules = ""
    if window_text:
        # Text written by someone else reached Claude: stays on until the conversation restarts.
        req.external_text = True
    return ContextParts(
        now=now or datetime.now().astimezone(),
        language=language,
        mode=current_mode(policy, src.mode_event()),
        window=shown_window,
        window_text=window_text or "",
        listening=src.listening(),
        memory=memory or "",
        rules=rules,
        accepted_offer=accepted_offer,
        recipe=recipe,
        extra=extra,
        earlier=earlier,
        timings=timings,
    )
