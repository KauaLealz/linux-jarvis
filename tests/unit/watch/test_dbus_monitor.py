"""The notification monitor and the screen-lock watch on a private session bus.

A throwaway ``dbus-daemon`` stands in for the session bus, with a fake notification
server and a fake ``org.gnome.ScreenSaver``; the user's real bus is never touched.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Annotated

import pytest
from dbus_fast import BusType
from dbus_fast.aio import MessageBus
from dbus_fast.annotations import DBusBool, DBusDict, DBusInt32, DBusSignature, DBusStr, DBusUInt32
from dbus_fast.service import ServiceInterface, dbus_method, dbus_signal

from linux_jarvis.watch.sources import NotificationMonitor, ScreenSaverWatch

StrList = Annotated[list[str], DBusSignature("as")]

pytestmark = pytest.mark.skipif(shutil.which("dbus-daemon") is None, reason="dbus-daemon missing")


@pytest.fixture
def private_bus(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    address = f"unix:path={tmp_path}/bus"
    proc = subprocess.Popen(
        ["dbus-daemon", "--session", "--nofork", "--nopidfile", f"--address={address}", "--print-address=1"],
        stdout=subprocess.PIPE,
        text=True,
    )
    assert proc.stdout is not None
    proc.stdout.readline()  # ready
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", address)
    yield address
    proc.terminate()
    proc.wait(5)


class FakeNotifications(ServiceInterface):
    def __init__(self) -> None:
        super().__init__("org.freedesktop.Notifications")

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
        return 7

    @dbus_method()
    def GetServerInformation(self) -> Annotated[list[str], DBusSignature("ssss")]:
        return ["fake", "test", "1", "1.2"]

    @dbus_method()
    def GetCapabilities(self) -> StrList:
        return ["actions", "body"]


class FakeScreenSaver(ServiceInterface):
    def __init__(self) -> None:
        super().__init__("org.gnome.ScreenSaver")
        self.active = False

    @dbus_method()
    def GetActive(self) -> DBusBool:
        return self.active

    @dbus_signal()
    def ActiveChanged(self) -> DBusBool:
        return self.active


async def _until(cond: object, timeout: float = 5.0) -> None:
    for _ in range(int(timeout / 0.05)):
        if callable(cond) and cond():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("timed out")


async def test_notify_calls_are_seen_and_own_ones_ignored(private_bus: str) -> None:
    server = await MessageBus(bus_type=BusType.SESSION).connect()
    server.export("/org/freedesktop/Notifications", FakeNotifications())
    await server.request_name("org.freedesktop.Notifications")
    seen: list[tuple[str, str, str]] = []
    mon = NotificationMonitor(lambda *a: seen.append(a), ignore_apps=("Jarvis",))
    mon.start()
    await _until(lambda: mon.running)
    env = {**os.environ, "DBUS_SESSION_BUS_ADDRESS": private_bus}
    for app, summary in (("Jarvis", "own offer"), ("Slack", "Build failed")):
        await asyncio.to_thread(
            subprocess.run, ["gdbus", "call", "--session", "--dest", "org.freedesktop.Notifications",
                             "--object-path", "/org/freedesktop/Notifications",
                             "--method", "org.freedesktop.Notifications.Notify",
                             app, "0", "", summary, "the body", "@as []",
                             "{'desktop-entry': <'com.slack.Slack'>}" if app == "Slack" else "@a{sv} {}", "--", "-1"],
            env=env, check=True, capture_output=True,
        )  # fmt: skip
    await _until(lambda: bool(seen))
    await asyncio.sleep(0.2)
    assert seen == [("com.slack.Slack", "Build failed", "the body")]
    await mon.stop()
    server.disconnect()


async def test_screen_lock_state(private_bus: str) -> None:
    server = await MessageBus(bus_type=BusType.SESSION).connect()
    saver = FakeScreenSaver()
    server.export("/org/gnome/ScreenSaver", saver)
    await server.request_name("org.gnome.ScreenSaver")
    states: list[bool] = []
    watch = ScreenSaverWatch(states.append)
    await watch.start()
    assert watch.available and states == [False]
    saver.active = True
    saver.ActiveChanged()
    await _until(lambda: states[-1] is True)
    await watch.stop()
    server.disconnect()


async def test_no_screensaver_is_not_fatal(private_bus: str) -> None:
    watch = ScreenSaverWatch(lambda _b: None)
    await watch.start()
    assert not watch.available
    await watch.stop()


async def test_screen_saver_that_comes_up_later_is_found(private_bus: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """At login gnome-shell may own the name after watch starts: the watch keeps trying."""
    monkeypatch.setattr(ScreenSaverWatch, "RETRY", (0.05,))
    states: list[bool] = []
    watch = ScreenSaverWatch(states.append)
    await watch.start()
    assert not watch.available and states == []
    server = await MessageBus(bus_type=BusType.SESSION).connect()
    saver = FakeScreenSaver()
    saver.active = True
    server.export("/org/gnome/ScreenSaver", saver)
    await server.request_name("org.gnome.ScreenSaver")
    await _until(lambda: watch.available)
    assert states == [True]
    await watch.stop()
    server.disconnect()
