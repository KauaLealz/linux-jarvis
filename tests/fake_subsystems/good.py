from __future__ import annotations

from linux_jarvis.server import Reply, Request
from linux_jarvis.subsystem import DaemonContext, DoctorCheck, Level, StatusValue, Subsystem, SubsystemStatus


class Good(Subsystem):
    name = "good"
    stopped = False

    async def start(self, ctx: DaemonContext) -> None:
        ctx.commands.add("echo", self.echo)

    async def echo(self, req: Request, reply: Reply) -> dict[str, object]:
        await reply.step(True, "echoing")
        return {"echo": req.arg("text")}

    async def stop(self) -> None:
        Good.stopped = True

    def status(self) -> SubsystemStatus:
        return SubsystemStatus(
            rows={"mode": StatusValue("Balanced"), "microphone": StatusValue("missing", Level.WARN)},
            today={"requests": 18, "refused": 1},
        )

    async def doctor_check(self) -> list[DoctorCheck]:
        return [DoctorCheck("Good thing", True), DoctorCheck("Fixable thing", False, "it is off", "turn on", True)]

    async def fix(self, check: str) -> DoctorCheck:
        return DoctorCheck(check, True, "fixed")


def create() -> Subsystem:
    return Good()
