"""Proof harness (not a test): jarvisd with the real schedule subsystem plus a stand-in core.

    JARVIS_HOME=/tmp/schedule-home JARVIS_SUBSYSTEMS=schedule,proofcore \
        uv run python -m tests.unit.schedule.proof_daemon

The stand-in core ("proofcore") registers a fake brain (no Claude calls), a policy that
allows read and edit, and the "ask" command: ``jarvis 'schedule {"action": "list"}'``
calls the schedule tool with those arguments, like Claude would. ReminderDue, Say and
Resumed events, and every brain.submit, go to $JARVIS_HOME/proof-events.jsonl.
"""

from __future__ import annotations

import json
import sys
import time
from typing import Any

from linux_jarvis import daemon, tools
from linux_jarvis.core.api import Quota, TurnResult
from linux_jarvis.core.events import Event, ReminderDue, Resumed, Say
from linux_jarvis.policy.types import Category, Origin, RequestContext, StubPolicy
from linux_jarvis.server import Reply, Request
from linux_jarvis.subsystem import DaemonContext, Subsystem
from linux_jarvis.tools import runtime


class ProofCore(Subsystem):
    name = "proofcore"

    async def start(self, ctx: DaemonContext) -> None:
        self.out = ctx.paths.config_dir.parent / "proof-events.jsonl"
        ctx.set_policy(StubPolicy(allow={Category.READ, Category.EDIT}))
        ctx.backends.register("brain", _Brain(self._write))
        ctx.commands.add("ask", self._ask)
        ctx.bus.subscribe((ReminderDue, Say, Resumed), self._event)

    def _write(self, data: dict[str, Any]) -> None:
        with self.out.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"at": time.strftime("%H:%M:%S"), **data}, ensure_ascii=False) + "\n")

    def _event(self, ev: Event) -> None:
        fields = {k: v for k, v in vars(ev).items() if k != "at"}
        self._write({"event": type(ev).__name__, **fields})

    async def _ask(self, req: Request, reply: Reply) -> dict[str, Any]:
        text = str(req.arg("text", ""))
        if not text.startswith("schedule "):
            return {"message": "proofcore only understands: schedule {json args}"}
        args = json.loads(text[len("schedule ") :])
        with runtime.using_request(RequestContext(origin=Origin.CLI, turn_id=1, peer=req.peer)):
            result = await tools.call("schedule", args)
        await reply.step(result.ok, f"schedule {args.get('action')}")
        await reply.say(result.to_text())
        return {"message": result.to_text()}


class _Brain:
    def __init__(self, write: Any) -> None:
        self._write = write

    async def oneshot(self, *, kind: Any, system: str, text: str, model: Any = "quick", tools: Any = "none") -> str:
        return ""

    async def submit(
        self,
        text: str,
        *,
        origin: Any,
        accepted_offer: str | None = None,
        extra_context: str = "",
        external_text: bool = False,
    ) -> TurnResult:
        self._write({"brain.submit": text[:120], "origin": str(origin), "extra": extra_context[:160]})
        return TurnResult(1, "done", f"(fake brain) did: {text[:60]}")

    def quota(self) -> Quota:
        return Quota(None, None)


def create() -> Subsystem:
    return ProofCore()


if __name__ == "__main__":
    daemon.SUBSYSTEMS = (*daemon.SUBSYSTEMS, ("proofcore", "tests.unit.schedule.proof_daemon"))
    sys.exit(daemon.main())
