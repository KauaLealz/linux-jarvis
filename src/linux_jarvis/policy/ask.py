"""Questions where the request was born, the auto-mode countdown and the click to loosen.

* ``question_for(action)``: the real fields of the action, never Claude's summary alone
  (I5, plan 1102-1103): what, app, site, then the tool's own fields (command, recipient...).
* ``ask(channel, question, cancel)``: 60 s without an answer is "no"; a stop is "no".
* ``countdown``: auto mode announces, waits 10 s and goes ahead unless cancelled.
* ``Confirmer``: loosening needs a click on a desktop notification (plan 1897-1899).
* ``OpenQuestions``: while any question is on screen, act and keys are frozen (plan 1917).

Owner: policy (K04).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from abc import ABC, abstractmethod
from collections.abc import Callable

from linux_jarvis import brand, errors
from linux_jarvis.core.events import CancelToken
from linux_jarvis.i18n import t
from linux_jarvis.policy.types import NO_ANSWER, Action, Answer, AskChannel, Question

log = logging.getLogger(__name__)

ASK_TIMEOUT = 60.0  # plan 1104: no answer in 60 s = no
COUNTDOWN_SECONDS = 10.0  # plan 359-360: "warns and does it in 10 s unless you cancel"
CONFIRM_TIMEOUT = 60.0
CANCEL, GO = "cancel", "go"


def question_fields(action: Action) -> dict[str, str]:
    fields: dict[str, str] = {t("policy.field.action"): action.summary}
    if action.app:
        fields[t("policy.field.app")] = action.app
    if action.site:
        fields[t("policy.field.site")] = action.site
    for key, value in action.fields.items():
        fields[str(key)] = str(value)
    return fields


def question_for(action: Action, *, timeout: float = ASK_TIMEOUT) -> Question:
    return Question(t("policy.ask.title", summary=action.summary), question_fields(action), ("yes", "no"), timeout)


async def _race_cancel(
    coro: asyncio.Future[Answer] | asyncio.Task[Answer], cancel: CancelToken, limit: float
) -> Answer:
    stop = asyncio.ensure_future(cancel.wait())
    try:
        done, _ = await asyncio.wait({coro, stop}, timeout=limit, return_when=asyncio.FIRST_COMPLETED)
        if coro in done and not coro.cancelled() and coro.exception() is None:
            return coro.result()
        if coro in done and coro.exception() is not None:
            log.warning("ask channel failed: %r", coro.exception())
        return NO_ANSWER
    finally:
        stop.cancel()
        if not coro.done():
            coro.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await coro


async def ask(channel: AskChannel, question: Question, cancel: CancelToken) -> Answer:
    """The user's answer; ``NO_ANSWER`` on timeout, on stop and when the channel fails."""
    task = asyncio.ensure_future(channel.ask(question))
    # The channel must time out itself; one extra second guards against one that does not.
    return await _race_cancel(task, cancel, question.timeout + 1.0)


async def countdown(
    channel: AskChannel, action: Action, cancel: CancelToken, *, seconds: float = COUNTDOWN_SECONDS
) -> bool:
    """Announce the action and wait ``seconds``. True = go ahead, False = cancelled."""
    question = Question(
        t("policy.countdown.title", summary=action.summary, seconds=f"{seconds:g}"),
        question_fields(action),
        (CANCEL, GO),  # the last option is what an empty answer means: go
        seconds,
    )
    started = time.monotonic()
    answer = await ask(channel, question, cancel)
    if cancel.cancelled or answer.value == CANCEL:
        return False
    # A "timeout" well before the end means the question closed early (Ctrl+C, lost
    # connection): that is a cancel.
    return not (answer.timed_out and time.monotonic() - started < seconds - 0.5)


# --------------------------------------------------------------------------- open questions


class OpenQuestions:
    """Questions on screen right now, from policy or from other modules (AskStarted)."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._open: dict[object, float] = {}  # key -> deadline
        self._clock = clock

    def opened(self, key: object, timeout: float) -> None:
        # A question nobody closes stops freezing a few seconds after its own timeout.
        self._open[key] = self._clock() + timeout + 5.0

    def closed(self, key: object) -> None:
        self._open.pop(key, None)

    def any(self) -> bool:
        now = self._clock()
        for key in [k for k, deadline in self._open.items() if deadline < now]:
            del self._open[key]
        return bool(self._open)

    def __len__(self) -> int:
        return len(self._open) if self.any() else 0


# --------------------------------------------------------------------------- click to loosen


class Confirmer(ABC):
    """Shows a notification with two buttons; the future resolves with the click."""

    @abstractmethod
    async def show(self, title: str, body: str, *, allow: str, deny: str, timeout: float) -> asyncio.Future[bool]:
        """Raise ``JarvisError`` when no notification can be shown (loosening is then refused)."""


class DesktopConfirmer(Confirmer):
    """desktop-notifier 6.3 over D-Bus (org.freedesktop.Notifications), critical urgency."""

    def __init__(self) -> None:
        self._notifier: object | None = None
        self._clearing: asyncio.Future[None] | None = None

    async def show(self, title: str, body: str, *, allow: str, deny: str, timeout: float) -> asyncio.Future[bool]:
        from desktop_notifier import Button, Capability, DesktopNotifier, Urgency

        if self._notifier is None:
            self._notifier = DesktopNotifier(app_name=brand.NAME)
        notifier: DesktopNotifier = self._notifier  # type: ignore[assignment]
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[bool] = loop.create_future()

        def settle(value: bool) -> None:
            if not fut.done():
                fut.set_result(value)

        dispatched: list[bool] = []
        try:
            caps = await asyncio.wait_for(notifier.get_capabilities(), 5.0)
            if Capability.BUTTONS not in caps:
                raise RuntimeError("the notification server shows no buttons")
            # send() never raises: it logs and skips on_dispatched when the server fails.
            nid = await asyncio.wait_for(
                notifier.send(
                    title=title,
                    message=body,
                    urgency=Urgency.Critical,
                    buttons=[
                        Button(title=allow, on_pressed=lambda: settle(True)),
                        Button(title=deny, on_pressed=lambda: settle(False)),
                    ],
                    on_dispatched=lambda: dispatched.append(True),
                    on_dismissed=lambda: settle(False),
                    timeout=int(timeout),
                ),
                5.0,
            )
            if not dispatched:
                raise RuntimeError("the notification was not delivered")
        except Exception as exc:
            log.warning("cannot show the confirmation notification: %r", exc)
            raise errors.JarvisError(
                t("policy.error.no_notification.what"), t("policy.error.no_notification.fix"), code="no_notification"
            ) from exc

        def expire() -> None:
            if not fut.done():
                fut.set_result(False)
                self._clearing = asyncio.ensure_future(notifier.clear(nid))

        handle = loop.call_later(timeout, expire)
        fut.add_done_callback(lambda _: handle.cancel())
        return fut
