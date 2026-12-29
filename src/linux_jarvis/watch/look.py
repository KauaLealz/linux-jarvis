"""The look, every minute (plan 2273-2297; A1, A2, A4, A5).

1. May it look? Interval on, quota under 95 %, screen unlocked; the window is read with
   ``tools.call("look")`` under ``RequestContext(origin=OFFER, proactive=True)``, so
   policy refuses blocked and on-request apps and the tool refuses private windows.
2. Changed? Window text against the previous look of that window, digits ignored:
   30 new characters or more (a clock or a progress bar does not count).
3. Good moment? Nothing typed in the last 3 s, no full screen, not quiet hours; during
   a call nothing (capture makes the only offer then: listen, O1).
4. Summary of at most 1500 characters, 5. one ``brain.oneshot(kind="look")``:
   ``<quiet/>`` or one sentence, 6. the offer limit (offers.py), 7. the offer.

A trigger (screen error, failed command, error notification) skips the one-minute wait,
never the other gates. Only an error on screen (a ``ScreenError`` trigger, or a new
alert or dialog line with an error word in the window just read) also skips the
offer limit (plan 2296). Never reads images. Owner: watch (K23).
"""

from __future__ import annotations

import asyncio
import datetime as dt
import difflib
import logging
import re
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from linux_jarvis import errors, i18n
from linux_jarvis.core.api import BrainBackend
from linux_jarvis.tools.result import ToolResult
from linux_jarvis.watch import events
from linux_jarvis.watch.events import Entry, Timeline, TriggerLog

log = logging.getLogger(__name__)

MIN_NEW_CHARS = 30  # plan 2278
TYPING_QUIET = 3.0  # seconds without typing (plan 2280)
SUMMARY_LIMIT = 1500  # characters (plan 2281)
QUOTA_SPACE = 80.0  # >= 80 %: look at most every 5 min
QUOTA_STOP = 95.0  # >= 95 %: stop looking until the quota resets
QUOTA_INTERVAL = 300.0
TRIGGER_TTL = 120.0  # a trigger waiting for a good moment gives up after 2 min
HELD_TTL = 60.0  # an answer waiting for a good moment to be shown
REPLY_LIMIT = 280  # one sentence
DIFF_CAP = 6000  # characters: above this a replaced block counts its new lines whole

_DIGITS = re.compile(r"\d+")
_SPACES = re.compile(r"\s+")
_QUIET_RE = re.compile(r"^(\d\d):(\d\d)-(\d\d):(\d\d)$")
_ALERT_LINE = re.compile(r"^\[\d+\]\s+(alert|dialog)\b")  # look's role names (desktop/model.py)


# --------------------------------------------------------------------------- change


def normalize(line: str) -> str:
    """Digits and spacing do not count as a change."""
    return _SPACES.sub(" ", _DIGITS.sub("#", line)).strip()


def _lines(text: str) -> list[str]:
    out = []
    for raw in text.splitlines():
        line = raw.strip()
        # the "full text: <path>" line of a long result names a new file every time
        if line and not line.startswith("... ") and "characters omitted; full text:" not in line:
            out.append(line)
    return out


def new_text(previous: list[str] | None, text: str) -> tuple[list[str], int]:
    """Lines of ``text`` not in the previous look (for the summary), and how many
    characters were really added since then (for the 30-character rule)."""
    lines = _lines(text)
    current = [normalize(line) for line in lines]
    if previous is None:
        return lines, sum(len(c) for c in current)
    seen = set(previous)
    fresh = [line for line, norm in zip(lines, current, strict=True) if norm not in seen]
    return fresh, inserted_chars(previous, current)


def inserted_chars(before: list[str], after: list[str]) -> int:
    """Characters added from ``before`` to ``after`` (normalized lines). Lines are matched
    first, then replaced blocks are compared character by character, so typing one
    character in a line counts 1, not the whole line. A line that only moved is not new."""
    seen = set(before)
    total = 0
    lines = difflib.SequenceMatcher(None, before, after, autojunk=False)
    for op, i1, i2, j1, j2 in lines.get_opcodes():
        if op == "insert":
            total += sum(len(line) for line in after[j1:j2] if line not in seen)
        elif op == "replace":
            old, new = "\n".join(before[i1:i2]), "\n".join(after[j1:j2])
            if len(old) + len(new) > DIFF_CAP:
                # shortcut: a whole new page counts its new lines whole (the character
                # diff is quadratic); fine, since that is far above 30 anyway.
                total += sum(len(line) for line in after[j1:j2] if line not in seen)
                continue
            chars = difflib.SequenceMatcher(None, old, new, autojunk=False)
            total += sum(b2 - b1 for tag, _a1, _a2, b1, b2 in chars.get_opcodes() if tag in ("insert", "replace"))
    return total


def fingerprint(text: str) -> list[str]:
    """What a look remembers of a window: its normalized lines, in order."""
    return [normalize(line) for line in _lines(text)]


def error_alert(fresh: list[str]) -> str | None:
    """A new alert or dialog line holding an error word: an error on screen."""
    return next((line for line in fresh if _ALERT_LINE.match(line) and events.trigger_line(line)), None)


# --------------------------------------------------------------------------- gates


def in_quiet_hours(spec: str, now: dt.datetime) -> bool:
    """``"22:00-07:30"`` (may wrap midnight). Empty or malformed = never quiet."""
    m = _QUIET_RE.match((spec or "").strip())
    if not m:
        return False
    h1, m1, h2, m2 = (int(g) for g in m.groups())
    start, end, cur = h1 * 60 + m1, h2 * 60 + m2, now.hour * 60 + now.minute
    if start == end:
        return False
    return start <= cur < end if start < end else cur >= start or cur < end


@dataclass
class Moment:
    """What decides whether now is a good time (A4)."""

    typed_at: float | None = None  # monotonic
    fullscreen: bool = False
    in_call: str | None = None  # app of the call
    quiet_hours: str = ""

    def bad_reason(self, mono: float, wall: dt.datetime) -> str:
        if self.typed_at is not None and mono - self.typed_at < TYPING_QUIET:
            return "typing"
        if self.fullscreen:
            return "fullscreen"
        if in_quiet_hours(self.quiet_hours, wall):
            return "quiet hours"
        if self.in_call:
            return "in a call"  # the only offer then is capture's "listen?" (O1)
        return ""


# --------------------------------------------------------------------------- summary


def _clip(text: str, n: int) -> str:
    text = _SPACES.sub(" ", text).strip()
    return text if len(text) <= n else text[: max(0, n - 1)] + "…"


def _hm(at: float) -> str:
    return dt.datetime.fromtimestamp(at).strftime("%H:%M")


def build_summary(
    *,
    now: float,
    timeline: Timeline,
    window: str,
    fresh: list[str],
    trigger: str | None,
    refused: list[tuple[str, str]],
    language: str = "",
    limit: int = SUMMARY_LIMIT,
) -> str:
    """Time, window timeline, notifications, other events, new text and what was refused."""
    head: list[str] = [f"Time: {dt.datetime.fromtimestamp(now).strftime('%A %H:%M')}"]
    if language:  # the prompt asks for "the user's language"; Claude cannot guess it
        head[0] += f"; user's language: {language}"
    wins = timeline.recent("window", now=now)[-6:]
    if wins:
        head.append("Windows: " + "; ".join(f"{_hm(e.at)} {e.app} “{_clip(e.text, 50)}”" for e in wins))
    notes = timeline.recent("notification", now=now)[-4:]
    if notes:
        head.append("Notifications: " + "; ".join(f"{_hm(e.at)} {e.app}: {_clip(e.text, 90)}" for e in notes))
    other = [e for k in ("terminal", "hook", "download", "call") for e in timeline.recent(k, now=now)]
    if other:
        other.sort(key=lambda e: e.at)
        head.append("Events: " + "; ".join(f"{_hm(e.at)} {e.kind} {e.app}: {_clip(e.text, 70)}" for e in other[-4:]))
    if trigger:
        head.append(f"Trigger: {_clip(trigger, 200)}")
    tail = ""
    if refused:
        tail = "Already refused (do not suggest again): " + "; ".join(_clip(text, 60) for _k, text in refused[:5])
    header = "\n".join(head)
    room = limit - len(header) - len(tail) - len(window) - 20
    body_lines: list[str] = []
    used = 0
    for line in fresh:
        line = _clip(line, 200)
        if used + len(line) + 1 > room:
            break
        body_lines.append(line)
        used += len(line) + 1
    parts = [header, f"New text in {_clip(window, 120)}:", *body_lines]
    if tail:
        parts.append(tail)
    return "\n".join(parts)[:limit]


def parse_reply(reply: str) -> str | None:
    """``<quiet/>`` (or nothing) -> None; else the first sentence line, at most 280 chars."""
    text = (reply or "").strip()
    if not text or "<quiet/>" in text.replace(" ", "").lower() or "<quiet>" in text.lower():
        return None
    first = next((line.strip() for line in text.splitlines() if line.strip()), "")
    return _clip(first, REPLY_LIMIT) or None


# --------------------------------------------------------------------------- the looker


@dataclass
class Trigger:
    source: str  # "screen", "terminal", "notification", "window", "hook"
    app: str
    line: str
    window: str = ""  # desktop window id to read (screen errors); "" = the active window
    at: float = 0.0  # monotonic
    key: str = ""  # once-a-day key, marked when a look with it has run ("" = none)


@dataclass
class Answer:
    """What a look produced, ready to be offered."""

    category: str  # "error" or "tip"
    app: str | None
    text: str
    urgent: bool
    context: str
    at: float = 0.0  # monotonic


LookCall = Callable[[str], Awaitable[ToolResult]]
OfferCall = Callable[[Answer], Awaitable[bool]]


@dataclass
class LookStats:
    looks: int = 0  # windows read
    asked: int = 0  # Haiku calls
    unchanged: int = 0
    skipped: dict[str, int] = field(default_factory=dict)
    last_look_at: float | None = None  # wall clock of the last window actually read
    last_reason: str = ""

    def skip(self, why: str) -> None:
        if why != self.last_reason:
            log.info("look skipped: %s", why)  # reasons only, never screen text
        self.skipped[why] = self.skipped.get(why, 0) + 1
        self.last_reason = why


class Looker:
    """One step per second (``tick``); looks when due and the gates allow it."""

    def __init__(
        self,
        *,
        read: LookCall,
        brain: Callable[[], BrainBackend],
        system_prompt: Callable[[], str],
        offer: OfferCall,
        refused: Callable[[], list[tuple[str, str]]],
        timeline: Timeline,
        seen: TriggerLog | None = None,
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
    ) -> None:
        self._read = read
        self._brain = brain
        self._system = system_prompt
        self._offer = offer
        self._refused = refused
        self.timeline = timeline
        self.clock = clock
        self.wall = wall
        self.interval: float | None = 60.0
        self.moment = Moment()
        self.seen = seen or TriggerLog()
        self.locked: bool | None = None  # None = not known yet: no look (plan 2299)
        self.quota_percent: float | None = None
        self.quota_resets: str | None = None
        self.stats = LookStats()
        self.triggers: list[Trigger] = []
        self.held: Answer | None = None
        self.on_looking: Callable[[bool], None] = lambda _on: None
        self._last_mono: float | None = None
        self._seen: OrderedDict[str, list[str]] = OrderedDict()  # window -> fingerprint
        self._task: asyncio.Task[None] | None = None

    # ----------------------------------------------------------------- state

    def effective_interval(self) -> float | None:
        if self.interval is None or self.paused_for_quota():
            return None
        percent = self.current_quota()
        if percent is not None and percent >= QUOTA_SPACE:
            return max(self.interval, QUOTA_INTERVAL)
        return self.interval

    def paused_for_quota(self) -> bool:
        percent = self.current_quota()
        return percent is not None and percent >= QUOTA_STOP

    def current_quota(self) -> float | None:
        """The last quota percent Claude sent, or None once its reset time has passed.

        Claude sends the quota only after a turn; while the look is paused it makes none,
        so without this the pause would outlast the reset until the user asked something."""
        if self.quota_percent is None or not self.quota_resets:
            return self.quota_percent
        try:
            resets = dt.datetime.fromisoformat(self.quota_resets).timestamp()  # naive = local time
        except ValueError:
            return self.quota_percent
        return None if resets <= self.wall() else self.quota_percent

    def set_interval(self, seconds: float | None) -> None:
        self.interval = seconds
        if seconds is None:
            self.triggers.clear()
            self.held = None
            if self._task is not None:
                self._task.cancel()  # "jarvis watch off" stops a look in flight

    def bad_moment(self, answer: Answer) -> str:
        """Why ``answer`` cannot be shown now ("" = it can). The offer path checks it last,
        since the Claude call takes time."""
        return self.moment.bad_reason(self.clock(), dt.datetime.fromtimestamp(self.wall()))

    def hold(self, answer: Answer) -> None:
        """Keep an answer until the moment is good (at most HELD_TTL after it was made)."""
        self.held = answer

    def add_trigger(self, trig: Trigger) -> None:
        if trig.key and any(tr.key == trig.key for tr in self.triggers):
            return  # already waiting
        trig.at = self.clock()
        self.triggers.append(trig)
        del self.triggers[:-5]

    # ----------------------------------------------------------------- loop

    async def tick(self) -> None:
        """One step; returns at once when a look is still running."""
        if self._task is not None:
            return
        self._task = asyncio.ensure_future(self._step())
        try:
            await self._task
        except asyncio.CancelledError:
            current = asyncio.current_task()
            if current is not None and current.cancelling():
                raise  # the service is stopping
            self.stats.skip("turned off")  # set_interval(None) cancelled the look
        finally:
            self._task = None

    async def _step(self) -> None:
        mono = self.clock()
        self.triggers = [tr for tr in self.triggers if mono - tr.at < TRIGGER_TTL]
        every = self.effective_interval()
        if every is None:
            return
        if self.locked is None:
            self.stats.skip("screen lock state unknown")
            return
        if self.locked:
            self.stats.skip("screen locked")
            return
        wall_now = dt.datetime.fromtimestamp(self.wall())
        if self.held is not None:
            await self._show_held(mono)
            return
        trigger = self.triggers[0] if self.triggers else None
        due = trigger is not None or self._last_mono is None or mono - self._last_mono >= every
        if not due:
            return
        why = self.moment.bad_reason(mono, wall_now)
        if why:
            self.stats.skip(why)
            return
        if trigger is not None:
            self.triggers.pop(0)
        self._last_mono = mono
        await self._look(trigger)

    async def _show_held(self, mono: float) -> None:
        held = self.held
        assert held is not None
        if mono - held.at > HELD_TTL:
            self.held = None
            self.stats.skip("moment passed")
            return
        if not self.bad_moment(held):
            self.held = None
            await self._offer(held)  # may hold it again

    async def _look(self, trigger: Trigger | None) -> None:
        self.on_looking(True)
        try:
            result = await self._read(trigger.window if trigger else "")
            if not result.ok:
                self.stats.skip(f"not allowed: {result.reason}")
                return
            self.stats.last_look_at = self.wall()
            self.stats.looks += 1
            text = result.text
            window = _lines(text)[0] if _lines(text) else (trigger.window if trigger else "active window")
            if trigger is not None and trigger.key:
                self.seen.mark(trigger.key)
            key = window  # the window line of the result: same window, same baseline
            previous = self._seen.get(key)
            fresh, count = new_text(previous, text)
            self._seen[key] = fingerprint(text)
            self._seen.move_to_end(key)
            while len(self._seen) > 20:
                self._seen.popitem(last=False)
            trigger_new = trigger is not None and normalize(trigger.line) not in (previous or [])
            screen_key = ""
            alert = error_alert(fresh) if trigger is None else None
            if alert is not None:
                key = events.trigger_key(f"screen:{_app_of(window) or ''}", alert)
                screen_key = "" if self.seen.seen_today(key) else key
            if count < MIN_NEW_CHARS and not trigger_new and not screen_key:
                self.stats.unchanged += 1
                self.stats.skip("unchanged")
                return
            summary = build_summary(
                now=self.wall(),
                timeline=self.timeline,
                window=window,
                fresh=fresh,
                trigger=f"{trigger.source} in {trigger.app}: {trigger.line}"
                if trigger
                else f"error on screen: {alert}"
                if screen_key
                else None,
                refused=self._refused(),
                language=i18n.language(),
            )
            try:
                reply = await self._brain().oneshot(kind="look", system=self._system(), text=summary, model="quick")
            except errors.JarvisError as exc:
                self.stats.skip(f"claude: {exc.code}")
                return
            self.stats.asked += 1
            if screen_key:
                self.seen.mark(screen_key)
            log.info("look asked Claude (%d characters, %d new)", len(summary), count)
            sentence = parse_reply(reply)
            if sentence is None:
                self.stats.skip("quiet")
                return
            has_error = trigger is not None or any(events.trigger_line(line) for line in fresh)
            wins = self.timeline.recent("window")
            app = trigger.app if trigger else (wins[-1].app if wins else _app_of(window))
            # Only an error on screen skips the offer limit (plan 2296); other triggers
            # skipped the one-minute wait and still wait for the 10-minute limit.
            urgent = (trigger is not None and trigger.source == "screen") or bool(screen_key)
            answer = Answer("error" if has_error else "tip", app, sentence, urgent, summary, self.clock())
            await self._offer(answer)
        finally:
            self.on_looking(False)

    def note(self, entry: Entry) -> None:
        self.timeline.add(entry)


def _app_of(window_line: str) -> str | None:
    """App name from the first line of a look ("window: Firefox | Gmail" -> "Firefox")."""
    line = window_line.removeprefix("window:").strip()
    app = line.split("|", 1)[0].strip()
    return app or None
