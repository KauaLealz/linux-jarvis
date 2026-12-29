from __future__ import annotations

from linux_jarvis.subsystem import DaemonContext, Subsystem


class Broken(Subsystem):
    name = "broken"

    async def start(self, ctx: DaemonContext) -> None:
        raise RuntimeError("no microphone library")


def create() -> Subsystem:
    return Broken()
