"""The watch subsystem: the local watcher and the proactive look (K22, K23).

Wires the sources (sources.py), the look (look.py) and the offers (offers.py) to the
daemon: the ``watch`` socket command (``jarvis watch 30s|1m|5m|off``, plus
``{"for": "download"}`` for L2), the "Watch" status row, the "offers" counter and
the doctor checks. The watcher never acts: windows are read through
``tools.call("look")`` as a proactive request, so policy applies, and an accepted
offer becomes a normal request (``brain.submit(origin=OFFER)``).

Owner: watch.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import logging
import os
import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from linux_jarvis import brand, errors, prompts, tools
from linux_jarvis.config import parse_duration
from linux_jarvis.core.events import (
    ActiveWindowChanged,
    AppWindowOpened,
    CallEnded,
    CallStarted,
    ClaudeCodeHook,
    DownloadDone,
    FullscreenChanged,
    LookChanged,
    NotificationSeen,
    OfferMade,
    OfferReplied,
    QuotaUpdate,
    ScreenError,
    ScreenLocked,
    TerminalStateChanged,
    UserTyped,
    WatchFor,
    WatchIntervalChanged,
)
from linux_jarvis.i18n import t
from linux_jarvis.integrations.browser.api import is_private_window
from linux_jarvis.policy.types import AppPermission, Origin, PolicyEngine, PolicyQueries, RequestContext
from linux_jarvis.server import Reply, Request
from linux_jarvis.subsystem import DaemonContext, DoctorCheck, Level, StatusValue, Subsystem, SubsystemStatus
from linux_jarvis.tools.result import ToolResult
from linux_jarvis.tools.runtime import using_request
from linux_jarvis.watch import strings
from linux_jarvis.watch.events import (
    Entry,
    Timeline,
    TriggerLog,
    private_title,
    trigger_key,
    trigger_line,
)
from linux_jarvis.watch.look import Answer, Looker, Trigger
from linux_jarvis.watch.offers import DesktopNotify, Notifier, Offer, OfferBook, kind_of
from linux_jarvis.watch.sources import (
    DownloadWatcher,
    NotificationMonitor,
    ScreenSaverWatch,
    TypingListener,
    downloads_dir,
)

log = logging.getLogger(__name__)

MIN_INTERVAL, MAX_INTERVAL = 10.0, 3600.0
GATE_CACHE = 60.0  # seconds a "may it notice this app?" answer is reused
OPEN_OFFER_TTL = 600.0  # an offer nobody answered in 10 min counts as ignored
TERMINAL_COOLDOWN = 600.0  # a failed command in the same Jarvis terminal triggers again after 10 min
TICK = 1.0
_APP_CHARS = re.compile(r"[^\w.\- ]+")


class AppGate:
    """May the watcher notice this app (its window titles, notifications, calls)?

    Only apps marked ``allowed``: blocked, on-request and new apps stay out. With a
    ``site`` (the browser tab's host) the stricter of the app and the site decides, so an
    on-request or blocked site in an allowed browser stays out too. Asks the policy's
    side-effect-free ``app_permission(app, site)``, so a notification sender or a window
    app never shows up as a pending "new app". Without the real engine (the stub is not
    ``PolicyQueries``) nothing is noticed.
    """

    def __init__(self, policy: Callable[[], PolicyEngine], clock: Callable[[], float] = time.monotonic) -> None:
        self._policy = policy
        self._clock = clock
        self._cache: dict[tuple[str, str | None], tuple[bool, float]] = {}

    async def allowed(self, app: str, site: str | None = None) -> bool:
        if not app:
            return False
        now = self._clock()
        hit = self._cache.get((app, site))
        if hit and now - hit[1] < GATE_CACHE:
            return hit[0]
        policy = self._policy()
        allowed = False
        if isinstance(policy, PolicyQueries):
            try:
                allowed = policy.app_permission(app, site) is AppPermission.ALLOWED
            except Exception:
                log.exception("policy could not say what %s allows", app)
        self._cache[(app, site)] = (allowed, now)
        return allowed

    def clear(self) -> None:
        self._cache.clear()


def is_browser(app: str) -> bool:
    # shortcut: the browser api exports no is_browser yet (asked in requests/policy.md); a
    # "private browsing" name counts as private exactly when the app is a browser. Same
    # trick as policy/engine.py; switch to the api helper once it exists.
    return is_private_window(app, "private browsing")


class WatchService(Subsystem):
    name = "watch"

    def __init__(
        self,
        *,
        notifier: Notifier | None = None,
        sources: bool = True,
        downloads: Path | None = None,
        tick: float = TICK,
    ) -> None:
        self.notifier: Notifier = notifier or DesktopNotify()
        self.use_sources = sources
        self.downloads_path = downloads
        self.tick_seconds = tick
        self.ctx: DaemonContext | None = None
        self.book: OfferBook | None = None
        self.timeline = Timeline()
        self.triggers = TriggerLog()
        self.contexts: dict[int, Answer] = {}  # offer id -> what the look saw (never stored)
        self.oneshots: list[tuple[str, str, float]] = []  # (kind, note, expires at)
        self.monitor: NotificationMonitor | None = None
        self.screensaver: ScreenSaverWatch | None = None
        self.typing: TypingListener | None = None
        self.downloads: DownloadWatcher | None = None
        self._tasks: set[asyncio.Task[Any]] = set()
        self._unsubscribe: list[Callable[[], None]] = []
        self._loop_task: asyncio.Task[None] | None = None
        self._quota_notice = ""  # "", "spaced", "paused": what was announced
        self._terminal_failed: dict[str, float] = {}  # terminal id -> monotonic
        self._last_maintenance = 0.0
        self.looker: Looker

    # ----------------------------------------------------------------- lifecycle

    async def start(self, ctx: DaemonContext) -> None:
        self.ctx = ctx
        self.book = OfferBook(ctx.paths.db_file)
        self.gate = AppGate(lambda: ctx.policy)
        self.looker = Looker(
            read=self._read,
            brain=lambda: ctx.backends.brain,
            system_prompt=lambda: prompts.load("watch"),
            offer=self.offer,
            refused=self.book.refused,
            timeline=self.timeline,
            seen=self.triggers,
        )
        self.looker.interval = parse_duration(str(ctx.config.get("watch.interval")))
        self.looker.moment.quiet_hours = str(ctx.config.get("voice.quiet_hours") or "")
        self.looker.on_looking = lambda on: ctx.bus.post(LookChanged(looking=on))
        ctx.commands.add("watch", self.on_watch)
        sub = ctx.bus.subscribe
        self._unsubscribe += [
            sub(ScreenError, self.on_screen_error),
            sub((ActiveWindowChanged, AppWindowOpened), self.on_window),
            sub(NotificationSeen, self.on_notification),
            sub(TerminalStateChanged, self.on_terminal),
            sub(ClaudeCodeHook, self.on_hook),
            sub(DownloadDone, self.on_download),
            sub(CallStarted, self.on_call_started),
            sub(CallEnded, self.on_call_ended),
            sub(ScreenLocked, lambda ev: self._set_locked(ev.locked)),
            sub(QuotaUpdate, self.on_quota),
            sub(OfferReplied, self.on_offer_replied),
            sub(WatchIntervalChanged, self.on_interval_event),
            sub(UserTyped, self.on_typed),
            sub(FullscreenChanged, self.on_fullscreen),
            sub(WatchFor, self.on_watch_for),
        ]
        if self.use_sources:
            self._start_sources(ctx)
        self._loop_task = asyncio.ensure_future(self._run())

    def _start_sources(self, ctx: DaemonContext) -> None:
        self.monitor = NotificationMonitor(
            lambda app, summary, body: ctx.bus.post(
                NotificationSeen(app=app, summary=f"{summary}: {body}" if body else summary)
            ),
            ignore_apps=(brand.NAME, brand.SLUG),
        )
        self.monitor.start()
        # watch posts ScreenLocked for everyone (schedule needs it); the handler below applies it
        self.screensaver = ScreenSaverWatch(lambda locked: ctx.bus.post(ScreenLocked(locked=locked)))
        self._spawn(self.screensaver.start())
        # One text-changed listener for the daemon: desktop's (started before watch) posts
        # UserTyped and leaves out act's own fills. Watch listens only without desktop.
        if not ctx.backends.is_built("desktop"):
            self.typing = TypingListener(lambda: ctx.bus.post(UserTyped()))
            with contextlib.suppress(RuntimeError):
                ctx.glib.call(self.typing.start_in_glib)
        folder = self.downloads_path or downloads_dir()
        self.downloads = DownloadWatcher(folder, lambda path: ctx.bus.post(DownloadDone(path=path)))
        self.downloads.start()

    async def stop(self) -> None:
        for unsubscribe in self._unsubscribe:
            unsubscribe()
        self._unsubscribe.clear()
        if self._loop_task is not None:
            self._loop_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._loop_task
        for task in list(self._tasks):
            task.cancel()
        if self.monitor:
            await self.monitor.stop()
        if self.screensaver:
            await self.screensaver.stop()
        if self.downloads:
            await self.downloads.stop()
        if self.typing and self.ctx is not None:
            with contextlib.suppress(Exception):
                await self.ctx.glib.run(self.typing.stop_in_glib, timeout=1.0)
        if self.book:
            self.book.close()

    def _spawn(self, coro: Any) -> None:
        task = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _run(self) -> None:
        while True:
            try:
                self._refresh_quota()
                await self.looker.tick()
                self._maintenance()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("watch step failed")
            await asyncio.sleep(self.tick_seconds)

    def _maintenance(self) -> None:
        now = time.time()
        if now - self._last_maintenance < 30:
            return
        self._last_maintenance = now
        assert self.book is not None
        for offer_id in self.book.expire_open(older_than=now - OPEN_OFFER_TTL):
            self._post(OfferReplied(offer_id=offer_id, reply="ignored"))
        mono = time.monotonic()
        self.contexts = {k: a for k, a in self.contexts.items() if mono - a.at < OPEN_OFFER_TTL}
        self.oneshots = [o for o in self.oneshots if o[2] > now]

    def _post(self, event: Any) -> None:
        if self.ctx is not None:
            self.ctx.bus.post(event)

    # ----------------------------------------------------------------- reading

    async def _read(self, window: str) -> ToolResult:
        """Read a window as the proactive look: policy decides, no image, never acts."""
        req = RequestContext(origin=Origin.OFFER, proactive=True)
        with using_request(req):
            return await tools.call("look", {"window": window})

    # ----------------------------------------------------------------- offers

    def offer_every(self) -> float:
        assert self.ctx is not None
        try:
            return parse_duration(str(self.ctx.config.get("watch.offer_every"))) or 600.0
        except ValueError:
            return 600.0

    async def offer(self, answer: Answer) -> bool:
        """Show one offer if the limit, the refused kinds and the moment allow it."""
        assert self.book is not None
        kind = kind_of(answer.category, answer.app)
        allowed, why = self.book.can_offer(kind, every=self.offer_every(), urgent=answer.urgent)
        if not allowed:
            self.looker.stats.skip(f"offer: {why}")
            return False
        why = self.looker.bad_moment(answer)
        if why:
            self.looker.stats.skip(f"offer held: {why}")
            self.looker.hold(answer)
            return False
        # The older offer becomes "ignored" but keeps its context: its notification may
        # still be on screen, and a late "Quero" there still works (for 10 min).
        for offer_id in self.book.expire_open(older_than=time.time() + 1):
            self._post(OfferReplied(offer_id=offer_id, reply="ignored"))
        offer = self.book.create(kind, answer.app, answer.text)
        self.contexts[offer.id] = answer
        self._post(OfferMade(offer_id=offer.id, kind=kind, text=offer.text, app=answer.app))
        log.info("offer %s made (%s)", offer.id, kind)
        try:
            await self.notifier.offer(offer, lambda reply: self._post(OfferReplied(offer_id=offer.id, reply=reply)))  # type: ignore[arg-type]
        except Exception as exc:
            log.warning("offer notification failed: %s", exc)
        return True

    async def on_offer_replied(self, ev: OfferReplied) -> None:
        assert self.book is not None and self.ctx is not None
        # offer_id 0: voice ("Jarvis, pode") answers the latest open offer
        offer = self.book.latest_open() if ev.offer_id == 0 else self.book.get(ev.offer_id)
        if offer is None or offer.reply not in (None, "ignored"):
            return  # the first real answer wins
        if ev.reply == "ignored":
            if offer.reply is None:
                self.book.reply(offer.id, "ignored")
            return
        blocked_before = offer.kind in self.book.blocked_kinds()
        self.book.reply(offer.id, ev.reply)
        if ev.reply in ("not_now", "never") and not blocked_before and offer.kind in self.book.blocked_kinds():
            await self._remember_refusal(offer)
        answer = self.contexts.pop(offer.id, None)
        if ev.reply != "yes" or answer is None:
            return
        try:
            await self.ctx.backends.brain.submit(
                offer.text,
                origin=Origin.OFFER,
                accepted_offer=offer.text,
                extra_context=answer.context,
            )
        except errors.JarvisError as exc:
            log.warning("accepted offer could not run: %s", exc.what)

    async def _remember_refusal(self, offer: Offer) -> None:
        """A kind refused twice (or "never") becomes a correction that does not expire.

        The note is a fixed sentence written here, never ``offer.text``: that sentence came
        from screen text other people control, and memory corrections are read as rules."""
        assert self.ctx is not None
        category, _, app = offer.kind.partition(":")
        what = "help with errors" if category == "error" else "tips"
        app = _APP_CHARS.sub("", app)[:60] or "desktop"
        try:
            await self.ctx.backends.memory.remember(
                f"Proactive look: the user does not want {what} offered about {app}.",
                kind="correction",
                about="watch",
                source="watch",
            )
        except errors.JarvisError as exc:
            log.info("refusal kept only in the offers table: %s", exc.what)

    # ----------------------------------------------------------------- events

    def _trigger(self, source: str, app: str, line: str, window: str = "", *, key: str | None = None) -> None:
        """Queue a trigger unless it already counted today. It counts (``mark``) only once
        a look with it has run; ``key=""`` skips the once-a-day rule."""
        key = trigger_key(f"{source}:{app}", line) if key is None else key
        if not key or not self.triggers.seen_today(key):
            self.looker.add_trigger(Trigger(source, app, line, window, key=key))

    async def on_screen_error(self, ev: ScreenError) -> None:
        # Only allowed apps; the look then reads that exact window (by id) through tools
        # (policy) before anything is said. Without an id a title part may resolve to
        # another app's window, so the event is dropped.
        if not ev.window_id:
            log.info("screen error from %s has no window id; ignored", ev.app)
            return
        if not await self.gate.allowed(ev.app):
            return
        line = trigger_line(ev.text) or (ev.text or ev.title).strip()[:200]
        self._trigger("screen", ev.app, line, window=ev.window_id)

    async def on_window(self, ev: ActiveWindowChanged | AppWindowOpened) -> None:
        site = ev.site if isinstance(ev, ActiveWindowChanged) else None
        if private_title(ev.title) or not await self.gate.allowed(ev.app, site):
            return
        # A browser tab's title says what the site shows (an inbox, a bank balance): it
        # goes in only when the tab's site is known and allowed (plan 309-332). An unknown
        # site may be an on-request or blocked one, so only "the browser" is noted.
        title = "" if site is None and is_browser(ev.app) else ev.title
        self.timeline.add(Entry(ev.at, "window", ev.app, title))
        line = trigger_line(title)
        if line:
            self._trigger("window", ev.app, line)

    async def on_notification(self, ev: NotificationSeen) -> None:
        # A browser's notification comes from some site the watcher cannot tell (it may
        # be on request or blocked), so browsers' notifications stay out.
        if is_browser(ev.app) or not await self.gate.allowed(ev.app):
            return
        self.timeline.add(Entry(ev.at, "notification", ev.app, ev.summary))
        line = trigger_line(ev.summary)
        if line:
            self._trigger("notification", ev.app, line)

    async def on_terminal(self, ev: TerminalStateChanged) -> None:
        code = ev.exit_code
        if ev.state in ("idle", "exited") and code not in (None, 0):
            text = f"{ev.terminal_id} finished with exit code {code}"
            self.timeline.add(Entry(ev.at, "terminal", ev.terminal_id, text))
            if ev.command:
                # The same failed command in the same terminal counts once a day (plan 2272).
                command = ev.command.strip()[:200]
                self._trigger(
                    "terminal",
                    ev.terminal_id,
                    f"`{command}` failed (exit {code})",
                    key=trigger_key(f"terminal:{ev.terminal_id}", command),
                )
                return
            # shortcut: shell did not name the command, so "the same trigger" cannot be told
            # apart; a failure in the same terminal counts again after 10 min.
            mono = time.monotonic()
            if mono - self._terminal_failed.get(ev.terminal_id, -TERMINAL_COOLDOWN) >= TERMINAL_COOLDOWN:
                self._terminal_failed[ev.terminal_id] = mono
                self._trigger("terminal", ev.terminal_id, f"command failed (exit {code})", key="")
        elif ev.state in ("asking", "exited"):
            self.timeline.add(Entry(ev.at, "terminal", ev.terminal_id, ev.state))

    async def on_hook(self, ev: ClaudeCodeHook) -> None:
        message = str(ev.payload.get("message") or ev.payload.get("reason") or "")[:200]
        self.timeline.add(Entry(ev.at, "hook", ev.terminal_id or "claude", f"{ev.hook} {message}".strip()))
        line = trigger_line(message)
        if line:
            self._trigger("hook", ev.terminal_id or "claude", line)

    async def on_download(self, ev: DownloadDone) -> None:
        name = os.path.basename(ev.path)
        self.timeline.add(Entry(ev.at, "download", "downloads", name))
        now = time.time()
        due = [o for o in self.oneshots if o[0] == "download" and o[2] > now]
        if not due:
            return
        self.oneshots = [o for o in self.oneshots if o not in due]
        note = next((n for _k, n, _e in due if n), "") or t("watch.download.done", file=name)
        try:
            await self.notifier.info(t("watch.download.title"), note)
        except Exception as exc:
            log.warning("download notification failed: %s", exc)

    async def on_watch_for(self, ev: WatchFor) -> None:
        self.oneshots.append((ev.kind, ev.note, time.time() + ev.expires_in))

    async def on_call_started(self, ev: CallStarted) -> None:
        # During a call the only offer is capture's "listen to it?" (O1): no looks here.
        self.looker.moment.in_call = ev.app
        if await self.gate.allowed(ev.app):
            self.timeline.add(Entry(ev.at, "call", ev.app, "started"))

    async def on_call_ended(self, ev: CallEnded) -> None:
        if self.looker.moment.in_call == ev.app:
            self.looker.moment.in_call = None
            if await self.gate.allowed(ev.app):
                self.timeline.add(Entry(ev.at, "call", ev.app, "ended"))

    def _set_locked(self, locked: bool) -> None:
        self.looker.locked = locked

    def on_typed(self, ev: UserTyped) -> None:
        self.looker.moment.typed_at = self.looker.clock() - max(0.0, time.time() - ev.at)

    def on_fullscreen(self, ev: FullscreenChanged) -> None:
        self.looker.moment.fullscreen = ev.fullscreen

    # ----------------------------------------------------------------- quota

    def on_quota(self, ev: QuotaUpdate) -> None:
        resets = dt.datetime.fromtimestamp(ev.resets_at).isoformat() if ev.resets_at else None
        self._apply_quota(ev.used_percent, resets)

    def _refresh_quota(self) -> None:
        assert self.ctx is not None
        try:
            quota = self.ctx.backends.brain.quota()
        except Exception:
            return
        if quota.used_percent is not None:
            self._apply_quota(quota.used_percent, quota.resets_at)

    def _apply_quota(self, percent: float, resets_at: str | None) -> None:
        self.looker.quota_percent = percent
        self.looker.quota_resets = resets_at or self.looker.quota_resets
        current = self.looker.current_quota()  # None once the reset time has passed
        state = "paused" if self.looker.paused_for_quota() else "spaced" if (current or 0) >= 80 else ""
        if state == self._quota_notice:
            return
        self._quota_notice = state
        if state and self.looker.interval is not None:
            message = (
                t("watch.quota.paused", percent=round(percent), when=self._when())
                if state == "paused"
                else t("watch.quota.spaced", percent=round(percent))
            )
            self._spawn(self._info(brand.NAME, message))

    async def _info(self, title: str, message: str) -> None:
        try:
            await self.notifier.info(title, message)
        except Exception as exc:
            log.warning("notification failed: %s", exc)

    def _when(self) -> str:
        resets = self.looker.quota_resets
        if not resets:
            return t("watch.when.unknown")
        try:
            return t("watch.when.at", time=dt.datetime.fromisoformat(resets).astimezone().strftime("%H:%M"))
        except ValueError:
            return t("watch.when.unknown")

    # ----------------------------------------------------------------- command

    async def on_watch(self, req: Request, reply: Reply) -> dict[str, Any]:
        """``jarvis watch 30s|1m|5m|off``; ``{"for": "download"}`` arms a one-shot watch (L2)."""
        target = req.arg("for")
        if target:
            if target != "download":
                raise errors.bad_argument(f"cannot watch for {target!r}; only: download", "watch")
            if self.downloads is None or not self.downloads.running:
                why = (self.downloads.error if self.downloads else "") or t("watch.downloads.not_running")
                raise errors.JarvisError(
                    t("watch.for.download_off", why=why), t("watch.for.download_off.fix"), code="watch_downloads_off"
                )
            await self.on_watch_for(WatchFor(kind="download", note=str(req.arg("note") or "")))
            return {"message": t("watch.for.download"), "armed": "download"}
        interval = str(req.arg("interval") or "")
        seconds = self._parse_interval(interval, req.arg("seconds"))
        self._apply_interval(seconds, save=True)
        self._post(WatchIntervalChanged(seconds=seconds))
        message = t("watch.off") if seconds is None else t("watch.set", interval=strings.interval_text(seconds))
        return {"message": message, "seconds": seconds}

    @staticmethod
    def _parse_interval(interval: str, seconds: Any) -> float | None:
        if interval.strip().lower() == "off":
            return None
        try:
            value = float(seconds) if seconds is not None else parse_duration(interval)
        except (TypeError, ValueError):
            value = None
        if value is None or not MIN_INTERVAL <= value <= MAX_INTERVAL:
            raise errors.bad_argument(t("watch.bad_interval", value=interval or seconds), "watch")
        return value

    def on_interval_event(self, ev: WatchIntervalChanged) -> None:
        """Voice ("para de olhar") and the tray post this; the command already applied it."""
        if ev.seconds is not None and not MIN_INTERVAL <= ev.seconds <= MAX_INTERVAL:
            log.warning("ignored a watch interval of %s s (allowed: 10-3600 s)", ev.seconds)
            return
        if ev.seconds != self.looker.interval:
            self._apply_interval(ev.seconds, save=True)

    def _apply_interval(self, seconds: float | None, *, save: bool) -> None:
        assert self.ctx is not None
        self.looker.set_interval(seconds)
        if seconds is not None:
            self._quota_notice = ""
        if save:
            try:
                self.ctx.config.set("watch.interval", strings.config_value(seconds))
                self.ctx.config.save()
            except (OSError, ValueError) as exc:
                log.warning("could not save watch.interval: %s", exc)

    # ----------------------------------------------------------------- status

    def status(self) -> SubsystemStatus:
        looker = getattr(self, "looker", None)
        if looker is None or self.book is None:
            return SubsystemStatus()
        today = {"offers": self.book.count_today()}
        if looker.interval is None:
            return SubsystemStatus(rows={"watch": StatusValue(t("watch.row.off"), Level.OFF)}, today=today)
        percent = round(looker.current_quota() or 0)
        if looker.paused_for_quota():
            row = StatusValue(t("watch.row.paused", percent=percent, when=self._when()), Level.WARN)
            return SubsystemStatus(Level.WARN, rows={"watch": row}, today=today)
        every = looker.effective_interval() or looker.interval
        interval = strings.interval_text(every)
        last = looker.stats.last_look_at
        if looker.locked is None:
            row = StatusValue(t("watch.row.no_lock", interval=interval), Level.WARN)
            return SubsystemStatus(Level.WARN, rows={"watch": row}, today=today)
        if last is None:
            row = StatusValue(t("watch.row.every_none", interval=interval))
        elif every != looker.interval:
            ago = strings.ago_text(time.time() - last)
            row = StatusValue(t("watch.row.spaced", interval=interval, percent=percent, ago=ago), Level.WARN)
        else:
            row = StatusValue(t("watch.row.every", interval=interval, ago=strings.ago_text(time.time() - last)))
        return SubsystemStatus(rows={"watch": row}, today=today)

    async def doctor_check(self) -> list[DoctorCheck]:
        fix = t("watch.doctor.fix_restart")
        checks: list[DoctorCheck] = []
        if self.monitor is not None:
            checks.append(
                DoctorCheck(
                    t("watch.doctor.notifications"),
                    self.monitor.running,
                    "" if self.monitor.running else f"{t('watch.doctor.notifications.off')} ({self.monitor.error})",
                    "" if self.monitor.running else fix,
                )
            )
        if self.downloads is not None:
            ok = self.downloads.running
            why = self.downloads.error or str(self.downloads.folder)
            detail = "" if ok else f"{t('watch.doctor.downloads.off')} ({why})"
            checks.append(DoctorCheck(t("watch.doctor.downloads"), ok, detail, "" if ok else fix))
        if self.typing is not None:
            ok = self.typing.available
            detail = "" if ok else f"{t('watch.doctor.typing.off')} ({self.typing.error})"
            checks.append(DoctorCheck(t("watch.doctor.typing"), ok, detail, "" if ok else fix))
        if self.screensaver is not None:
            ok = self.screensaver.available
            checks.append(
                DoctorCheck(t("watch.doctor.lock"), ok, "" if ok else t("watch.doctor.lock.off"), "" if ok else fix)
            )
        return checks


def create() -> Subsystem:
    return WatchService()
