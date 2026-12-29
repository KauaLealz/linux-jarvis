"""A fake org.freedesktop.Notifications server for proofs on a private session bus.

Logs every Notify call to ``$RIG/notify.jsonl``. Writing a button title (for example
``Quero``) to ``$RIG/press`` presses that button on the latest notification that has
it, by emitting ``ActionInvoked`` the way GNOME Shell does.

    dbus-run-session -- python -m tests.unit.watch.fake_notify_server
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path
from typing import Annotated, Any

from dbus_fast import BusType
from dbus_fast.aio import MessageBus
from dbus_fast.annotations import DBusDict, DBusInt32, DBusSignature, DBusStr, DBusUInt32
from dbus_fast.service import ServiceInterface, dbus_method, dbus_signal

StrList = Annotated[list[str], DBusSignature("as")]


class Server(ServiceInterface):
    def __init__(self, folder: Path) -> None:
        super().__init__("org.freedesktop.Notifications")
        self.folder = folder
        self.next_id = 0
        self.sent: list[dict[str, Any]] = []

    @dbus_method()
    def Notify(
        self,
        app: DBusStr,
        rid: DBusUInt32,
        icon: DBusStr,
        summary: DBusStr,
        body: DBusStr,
        actions: StrList,
        hints: DBusDict,
        t: DBusInt32,
    ) -> DBusUInt32:
        self.next_id += 1
        buttons = dict(zip(actions[1::2], actions[0::2], strict=False))  # title -> key
        entry = {"id": self.next_id, "at": round(time.time(), 2), "app": app, "summary": summary, "body": body}
        entry["buttons"] = list(buttons)
        with (self.folder / "notify.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
        self.sent.append({**entry, "keys": buttons})
        return self.next_id

    @dbus_method()
    def CloseNotification(self, nid: DBusUInt32):
        return None

    @dbus_method()
    def GetCapabilities(self) -> StrList:
        return ["actions", "body", "persistence"]

    @dbus_method()
    def GetServerInformation(self) -> Annotated[list[str], DBusSignature("ssss")]:
        return ["fake-notify", "jarvis-proof", "1", "1.2"]

    @dbus_signal()
    def ActionInvoked(self, nid: int, key: str) -> Annotated[list[Any], DBusSignature("us")]:
        return [nid, key]


async def main() -> None:
    folder = Path(os.environ["RIG"])
    bus = await MessageBus(bus_type=BusType.SESSION).connect()
    server = Server(folder)
    bus.export("/org/freedesktop/Notifications", server)
    await bus.request_name("org.freedesktop.Notifications")
    press = folder / "press"
    while True:
        await asyncio.sleep(0.2)
        try:
            title = press.read_text(encoding="utf-8").strip()
            press.unlink()
        except OSError:
            continue
        for sent in reversed(server.sent):
            if title in sent["keys"]:
                server.ActionInvoked(sent["id"], sent["keys"][title])
                break


if __name__ == "__main__":
    asyncio.run(main())
