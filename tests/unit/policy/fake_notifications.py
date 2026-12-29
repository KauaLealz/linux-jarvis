"""A stand-in org.freedesktop.Notifications server for proofs on a PRIVATE session bus.

Run it inside ``dbus-run-session`` so no notification reaches the user's screen::

    dbus-run-session -- sh -c 'python tests/unit/policy/fake_notifications.py /tmp/x & ...'

Every Notify call is appended to ``<dir>/notifications.jsonl``. Writing a button title
to ``<dir>/click`` (for example ``echo Allow > <dir>/click``) emits ``ActionInvoked``
for that button of the newest notification: the same signal GNOME Shell sends when the
user clicks it. Not a test module (no ``test_`` prefix).
"""

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

from dbus_fast import Variant
from dbus_fast.aio import MessageBus
from dbus_fast.service import ServiceInterface, method, signal

PATH = "/org/freedesktop/Notifications"
NAME = "org.freedesktop.Notifications"


def sig(**types: str) -> Any:
    """D-Bus signatures for dbus-fast, set as annotations (``ret`` = the return type)."""

    def apply(fn: Any) -> Any:
        fn.__annotations__ = {("return" if k == "ret" else k): v for k, v in types.items()}
        return fn

    return apply


class Notifications(ServiceInterface):
    def __init__(self, out: Path) -> None:
        super().__init__(NAME)
        self.out = out
        self.next_id = 0
        self.actions: dict[int, list[str]] = {}

    @method(name="GetCapabilities")
    @sig(ret="as")
    def get_capabilities(self):
        return ["actions", "body", "persistence"]

    @method(name="GetServerInformation")
    @sig(ret="ssss")
    def get_server_information(self):
        return ["fake-notifications", "jarvis-proof", "1.0", "1.2"]

    @method(name="Notify")
    @sig(
        app_name="s",
        replaces_id="u",
        app_icon="s",
        summary="s",
        body="s",
        actions="as",
        hints="a{sv}",
        timeout="i",
        ret="u",
    )
    def notify(self, app_name, replaces_id, app_icon, summary, body, actions, hints, timeout):
        self.next_id += 1
        self.actions[self.next_id] = list(actions)
        urgency = hints.get("urgency")
        record = {
            "id": self.next_id,
            "app": app_name,
            "summary": summary,
            "body": body,
            "buttons": list(actions[1::2]),
            "urgency": urgency.value if isinstance(urgency, Variant) else None,
            "timeout": timeout,
        }
        with self.out.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        return self.next_id

    @method(name="CloseNotification")
    @sig(nid="u")
    def close_notification(self, nid):
        self.actions.pop(nid, None)
        self.notification_closed(nid, 3)

    @signal(name="ActionInvoked")
    @sig(ret="us")
    def action_invoked(self, nid, key):
        return [nid, key]

    @signal(name="NotificationClosed")
    @sig(ret="uu")
    def notification_closed(self, nid, reason):
        return [nid, reason]

    def click(self, title: str) -> bool:
        if not self.actions:
            return False
        nid = max(self.actions)
        pairs = self.actions[nid]
        for key, label in zip(pairs[::2], pairs[1::2], strict=False):
            if label == title:
                self.action_invoked(nid, key)
                self.actions.pop(nid, None)
                with self.out.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps({"clicked": nid, "button": title}) + "\n")
                return True
        return False


async def main(directory: Path) -> None:
    server = Notifications(directory / "notifications.jsonl")
    bus = await MessageBus().connect()
    bus.export(PATH, server)
    await bus.request_name(NAME)
    (directory / "ready").write_text("ok")
    trigger = directory / "click"
    while True:
        await asyncio.sleep(0.1)
        if trigger.exists():
            title = trigger.read_text().strip()
            trigger.unlink()
            server.click(title)


if __name__ == "__main__":
    target = Path(sys.argv[1])
    target.mkdir(parents=True, exist_ok=True)
    asyncio.run(main(target))
