"""Stand-in org.gnome.ScreenSaver on a private session bus. Lock state = contents of a file
("1" locked, "0" unlocked); a change emits ActiveChanged."""

import asyncio
import sys
from pathlib import Path
from typing import Annotated

from dbus_fast.aio import MessageBus
from dbus_fast.annotations import DBusSignature
from dbus_fast.service import ServiceInterface, method, signal


class Saver(ServiceInterface):
    def __init__(self, f: Path) -> None:
        super().__init__("org.gnome.ScreenSaver")
        self.f = f

    def state(self) -> str:
        return self.f.read_text().strip()

    @method()
    def GetActive(self) -> Annotated[bool, DBusSignature("b")]:
        return self.state() == "1"

    @signal()
    def ActiveChanged(self, active: bool) -> Annotated[bool, DBusSignature("b")]:
        return active


async def main() -> None:
    addr, f = sys.argv[1], Path(sys.argv[2])
    bus = await MessageBus(bus_address=addr).connect()
    s = Saver(f)
    bus.export("/org/gnome/ScreenSaver", s)
    await bus.request_name("org.gnome.ScreenSaver")
    last = s.state()
    while True:
        await asyncio.sleep(0.2)
        now = s.state()
        if now != last:
            last = now
            s.ActiveChanged(now == "1")


if __name__ == "__main__":
    asyncio.run(main())
