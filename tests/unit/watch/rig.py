"""Proof rig: a subsystem that stands in for desktop, policy and brain in a real daemon.

Started by ``proof_daemon.py`` before ``watch``. Controlled through files in ``$RIG``:

* ``window.txt``: the text of the active window (read on every look);
* ``ctl``: one command per line, consumed every 0.2 s:
  ``error <title>|<text>``, ``errorfrom <app>|<title>|<text>``, ``typing <seconds>``, ``call <app>``, ``endcall <app>``,
  ``quota <percent>``, ``app <desktop id>``, ``lock 0|1``;
  the private bus has no ``org.gnome.ScreenSaver``, so the rig says "unlocked" at start;
* ``brain.log``: one JSON line per Claude call (summary and reply) and per submit.

Only for proofs; never imported by the product.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import time
from dataclasses import replace
from pathlib import Path
from typing import Any, Literal

from linux_jarvis.core.api import ModelTier, OneshotKind, TurnResult
from linux_jarvis.core.events import CallEnded, CallStarted, CancelToken, ScreenError, ScreenLocked, UserTyped
from linux_jarvis.desktop.api import Snapshot, WindowInfo
from linux_jarvis.policy.types import Origin
from linux_jarvis.subsystem import DaemonContext, Subsystem
from tests import fakes
from tests.unit.watch.helpers import FakeBrain, ScriptedDesktop, WatchPolicy


class FileDesktop(ScriptedDesktop):
    def __init__(self, folder: Path) -> None:
        super().__init__()
        self.folder = folder

    async def look(self, window: WindowInfo, *, find: str | None, image: bool, cancel: CancelToken) -> Snapshot:
        with contextlib.suppress(OSError):
            self.text = (self.folder / "window.txt").read_text(encoding="utf-8")
        self._log({"read": window.app, "at": round(time.time(), 2)})
        return await super().look(window, find=find, image=image, cancel=cancel)

    def _log(self, data: dict[str, Any]) -> None:
        with (self.folder / "desktop.log").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(data, ensure_ascii=False) + "\n")


class LoggingBrain(FakeBrain):
    def __init__(self, folder: Path) -> None:
        super().__init__()
        self.folder = folder

    def _log(self, data: dict[str, Any]) -> None:
        with (self.folder / "brain.log").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(data, ensure_ascii=False) + "\n")

    async def oneshot(
        self,
        *,
        kind: OneshotKind,
        system: str,
        text: str,
        model: ModelTier = "quick",
        tools: Literal["none", "memory"] = "none",
    ) -> str:
        reply = await super().oneshot(kind=kind, system=system, text=text, model=model, tools=tools)
        self._log({"oneshot": kind, "model": model, "at": round(time.time(), 2), "chars": len(text), "reply": reply})
        (self.folder / f"summary-{len(self.looks)}.txt").write_text(text, encoding="utf-8")
        return reply

    async def submit(
        self, text: str, *, origin: Origin, accepted_offer: str | None = None, extra_context: str = ""
    ) -> TurnResult:
        self._log(
            {"submit": text, "origin": str(origin), "accepted_offer": accepted_offer, "at": round(time.time(), 2)}
        )
        return await super().submit(text, origin=origin, accepted_offer=accepted_offer, extra_context=extra_context)


class Rig(Subsystem):
    name = "rig"

    async def start(self, ctx: DaemonContext) -> None:
        self.ctx = ctx
        self.folder = Path(os.environ["RIG"])
        self.desktop = FileDesktop(self.folder)
        self.brain = LoggingBrain(self.folder)
        ctx.backends.register("desktop", self.desktop)
        ctx.backends.register("brain", self.brain)
        ctx.backends.register("memory", fakes.FakeMemory())
        ctx.set_policy(WatchPolicy())
        self.task = asyncio.ensure_future(self._control())

    async def _control(self) -> None:
        ctl = self.folder / "ctl"
        await asyncio.sleep(0.5)  # watch has subscribed by now
        self.ctx.bus.post(ScreenLocked(locked=False))
        while True:
            await asyncio.sleep(0.2)
            try:
                lines = ctl.read_text(encoding="utf-8").splitlines()
                ctl.unlink()
            except OSError:
                continue
            for line in lines:
                cmd, _, arg = line.strip().partition(" ")
                await self._run(cmd, arg)

    async def _run(self, cmd: str, arg: str) -> None:
        bus = self.ctx.bus
        if cmd == "error":
            title, _, text = arg.partition("|")
            bus.post(ScreenError(app=self.desktop.win.app, title=title, text=text, window_id=self.desktop.win.id))
        elif cmd == "errorfrom":
            app, _, rest = arg.partition("|")
            title, _, text = rest.partition("|")
            bus.post(ScreenError(app=app, title=title, text=text, window_id=self.desktop.win.id))
        elif cmd == "typing":
            end = time.monotonic() + float(arg or 1)
            while time.monotonic() < end:
                bus.post(UserTyped())
                await asyncio.sleep(0.5)
        elif cmd == "call":
            bus.post(CallStarted(app=arg))
        elif cmd == "endcall":
            bus.post(CallEnded(app=arg))
        elif cmd == "quota":
            self.brain.used_percent = float(arg)
        elif cmd == "lock":
            bus.post(ScreenLocked(locked=arg.strip() == "1"))
        elif cmd == "app":
            self.desktop.win = replace(self.desktop.win, app=arg)

    async def stop(self) -> None:
        self.task.cancel()


def create() -> Subsystem:
    return Rig()
