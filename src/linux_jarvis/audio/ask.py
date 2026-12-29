"""Questions that are not born in a terminal: a desktop notification with one button per
option (org.freedesktop.Notifications on the session bus).

Plan 553-554 ("by voice, spoken and in a notification with buttons") and 1104 (no answer
in 60 s is "no"). ``NotificationAsk`` is the channel of schedule and offer requests; the
voice channel (``service.VoiceAsk``) speaks the question and adds a spoken "sim"/"não" to
the same notification. ``choose`` and ``notify`` are the two calls other modules may use
for their own notifications (requests/shell.md, requests/capture.md).
"""

from __future__ import annotations

import asyncio
import contextlib
import html
import logging
from collections.abc import Sequence
from typing import Any

from linux_jarvis import brand, i18n
from linux_jarvis.policy.types import NO_ANSWER, Answer, AskChannel, Question

log = logging.getLogger(__name__)

_DEST = "org.freedesktop.Notifications"
_PATH = "/org/freedesktop/Notifications"

i18n.register(
    "voice.ask",
    {
        "en": {
            "voice.option.yes": "Yes",
            "voice.option.no": "No",
            "voice.option.cancel": "Cancel",
            "voice.option.go": "Do it now",
        },
        "pt": {
            "voice.option.yes": "Sim",
            "voice.option.no": "Não",
            "voice.option.cancel": "Cancelar",
            "voice.option.go": "Fazer agora",
        },
    },
)

#: A spoken answer and the options it stands for, in order (the countdown asks
#: ``("cancel", "go")``: "sim" there means go on, "não" means cancel).
SPOKEN: dict[str, tuple[str, ...]] = {"yes": ("yes", "go"), "no": ("no", "cancel")}


def label(option: str) -> str:
    key = f"voice.option.{option}"
    text = i18n.t(key)
    return option if text == key else text


def body_of(question: Question) -> str:
    """The real fields of the action, one per line (I5: action, target and content)."""
    return "\n".join(f"{k}: {v}" for k, v in question.fields.items())


def option_for(said: str, options: Sequence[str]) -> str | None:
    """The option a spoken "yes"/"no" picks, or None when it fits none of them."""
    return next((o for o in SPOKEN.get(said, ()) if o in options), None)


def answer_for(value: str | None, options: Sequence[str]) -> Answer:
    """No answer, a closed notification or an unknown value is "no" (``NO_ANSWER``)."""
    return Answer(value) if value is not None and value in options else NO_ANSWER


async def choose(
    title: str,
    body: str,
    options: Sequence[str],
    *,
    timeout: float,
    urgent: bool = False,
    spoken: asyncio.Future[str] | None = None,
    bus_address: str | None = None,
) -> str | None:
    """Show ``title``/``body`` with one button per option and wait at most ``timeout`` s.

    Returns the option clicked, or the value ``spoken`` resolves with (the voice channel),
    whichever comes first; None on timeout, dismissal or when no notification can be shown.
    The notification never stays on screen after the answer."""
    try:
        from dbus_fast import Message, Variant
        from dbus_fast.aio import MessageBus

        bus = await MessageBus(bus_address=bus_address).connect()
    except Exception as exc:
        log.warning("no notification bus: %s", exc)
        return None
    loop = asyncio.get_running_loop()
    clicked: asyncio.Future[str | None] = loop.create_future()
    nid: list[int] = []
    early: list[tuple[str, list[Any]]] = []

    def handle(member: str, args: list[Any]) -> None:
        if not args or args[0] != nid[0] or clicked.done():
            return
        clicked.set_result(str(args[1]) if member == "ActionInvoked" else None)

    def on_message(msg: Any) -> None:
        if msg.interface != _DEST or msg.member not in ("ActionInvoked", "NotificationClosed"):
            return
        if nid:
            handle(msg.member, list(msg.body))
        else:  # the signal may arrive before the reply with our id
            early.append((msg.member, list(msg.body)))

    actions: list[str] = []
    for option in options:
        actions += [option, label(option)]
    try:
        await bus.call(
            Message(
                destination="org.freedesktop.DBus",
                path="/org/freedesktop/DBus",
                interface="org.freedesktop.DBus",
                member="AddMatch",
                signature="s",
                body=[f"type='signal',interface='{_DEST}'"],
            )
        )
        bus.add_message_handler(on_message)
        reply = await bus.call(
            Message(
                destination=_DEST,
                path=_PATH,
                interface=_DEST,
                member="Notify",
                signature="susssasa{sv}i",
                body=[
                    brand.NAME,
                    0,
                    "dialog-question",
                    title,
                    html.escape(body, quote=False),  # the body is markup for GNOME
                    actions,
                    {"urgency": Variant("y", 2 if urgent else 1)},
                    int(timeout * 1000),
                ],
            )
        )
        if reply is None or not reply.body:
            return None
        nid.append(int(reply.body[0]))
        for member, args in early:
            handle(member, args)
        waiting: set[asyncio.Future[Any]] = {clicked} if spoken is None else {clicked, spoken}
        done, _ = await asyncio.wait(waiting, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
        for fut in (clicked, spoken):
            if fut is not None and fut in done and not fut.cancelled():
                value = fut.result()
                return value if value in options else None
        return None
    except Exception as exc:
        log.warning("notification question failed: %s", exc)
        return None
    finally:
        if nid:  # answered by voice, timed out or failed: take it off the screen
            with contextlib.suppress(Exception):
                await bus.call(
                    Message(
                        destination=_DEST,
                        path=_PATH,
                        interface=_DEST,
                        member="CloseNotification",
                        signature="u",
                        body=[nid[0]],
                    )
                )
        bus.disconnect()


async def notify(title: str, body: str, *, bus_address: str | None = None) -> None:
    """A plain notification (no buttons). Never raises."""
    try:
        from dbus_fast import Message, Variant
        from dbus_fast.aio import MessageBus

        bus = await MessageBus(bus_address=bus_address).connect()
    except Exception as exc:
        log.warning("no notification bus: %s", exc)
        return
    try:
        await bus.call(
            Message(
                destination=_DEST,
                path=_PATH,
                interface=_DEST,
                member="Notify",
                signature="susssasa{sv}i",
                body=[brand.NAME, 0, "", title, html.escape(body, quote=False), [], {"urgency": Variant("y", 1)}, -1],
            )
        )
    except Exception as exc:
        log.warning("notification failed: %s", exc)
    finally:
        bus.disconnect()


class NotificationAsk(AskChannel):
    """Schedule and offer requests: the question as a notification with buttons."""

    def __init__(self, bus_address: str | None = None) -> None:
        self.bus_address = bus_address

    async def ask(self, question: Question) -> Answer:
        value = await choose(
            question.title,
            body_of(question),
            question.options,
            timeout=question.timeout,
            urgent=question.urgent,
            bus_address=self.bus_address,
        )
        return answer_for(value, question.options)
