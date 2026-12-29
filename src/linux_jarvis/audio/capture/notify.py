"""A question as a desktop notification with buttons (org.freedesktop.Notifications).

Used for capture's questions that are not born in a terminal: the call offer (O1), "did
it end?", "record your voice?" and the end-of-meeting list. No answer in time is "no".

shortcut: capture's own small channel; replace with the shared notification AskChannel
from voice/setup when it exists (requests/foundation.md).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import Any

from linux_jarvis import brand
from linux_jarvis.audio.capture import texts  # noqa: F401 - registers the strings
from linux_jarvis.i18n import t
from linux_jarvis.policy.types import NO_ANSWER, Answer, AskChannel, Question

log = logging.getLogger(__name__)

_DEST = "org.freedesktop.Notifications"
_PATH = "/org/freedesktop/Notifications"


def body_text(question: Question) -> str:
    return "\n".join(f"{k}: {v}" for k, v in question.fields.items())


def actions(question: Question) -> list[str]:
    out: list[str] = []
    for option in question.options:
        out += [option, t(f"capture.option.{option}")]
    return out


class NotificationAsk(AskChannel):
    def __init__(self, bus_address: str | None = None) -> None:
        self.bus_address = bus_address

    async def ask(self, question: Question) -> Answer:
        try:
            from dbus_fast import Message, Variant
            from dbus_fast.aio import MessageBus

            bus = await MessageBus(bus_address=self.bus_address).connect()
        except Exception as exc:
            log.warning("no notification bus: %s", exc)
            return NO_ANSWER
        loop = asyncio.get_running_loop()
        answer: asyncio.Future[str | None] = loop.create_future()
        nid: list[int] = []
        early: list[tuple[str, list[Any]]] = []

        def on_message(msg: Any) -> None:
            if msg.interface != _DEST or msg.member not in ("ActionInvoked", "NotificationClosed"):
                return
            if not nid:
                early.append((msg.member, list(msg.body)))
                return
            handle(msg.member, list(msg.body))

        def handle(member: str, body: list[Any]) -> None:
            if not body or body[0] != nid[0] or answer.done():
                return
            answer.set_result(str(body[1]) if member == "ActionInvoked" else None)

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
                        "audio-input-microphone",
                        question.title,
                        body_text(question),
                        actions(question),
                        {"urgency": Variant("y", 2 if question.urgent else 1), "resident": Variant("b", True)},
                        int(question.timeout * 1000),
                    ],
                )
            )
            if not reply.body:
                return NO_ANSWER
            nid.append(int(reply.body[0]))
            for member, body in early:
                handle(member, body)
            try:
                value = await asyncio.wait_for(answer, question.timeout)
            except TimeoutError:
                value = None
            if value is None:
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
                return NO_ANSWER
            return Answer(value if value in question.options else question.options[-1])
        except Exception as exc:
            log.warning("notification question failed: %s", exc)
            return NO_ANSWER
        finally:
            bus.disconnect()
