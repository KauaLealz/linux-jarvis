"""integrations.mcp subsystem: registers the ``mcp`` backend and the ``mcp`` and ``rules``
socket commands, connects to the enabled servers in the background, and fills the
"MCPs" status row (✓ name / ✗ name with the fix).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import Any

from linux_jarvis import brand, errors
from linux_jarvis.core.events import Resumed
from linux_jarvis.errors import JarvisError, bad_argument
from linux_jarvis.i18n import t
from linux_jarvis.server import Reply, ReplyAskChannel, Request
from linux_jarvis.subsystem import DaemonContext, DoctorCheck, Level, StatusValue, Subsystem, SubsystemStatus

from . import manage, rules
from .backend import McpManager

log = logging.getLogger(__name__)


class McpService(Subsystem):
    name = "integrations.mcp"

    def __init__(self) -> None:
        self.mgr: McpManager | None = None
        self.ctx: DaemonContext | None = None
        self._tasks: list[asyncio.Task[None]] = []
        self._unsubscribe: Any = None

    async def start(self, ctx: DaemonContext) -> None:
        self.ctx = ctx

        def redact(text: str) -> str:
            try:
                return ctx.backends.secrets.redact(text)
            except JarvisError:  # the secret filter is not built yet
                return text

        self.mgr = McpManager(ctx.paths, policy=lambda: ctx.policy, bus=ctx.bus, redact=redact)
        ctx.backends.register("mcp", self.mgr)
        ctx.commands.add("mcp", self.on_mcp)
        ctx.commands.add("rules", self.on_rules)
        self._tasks = [
            asyncio.create_task(self.mgr.connect_all(), name="mcp-connect-all"),
            asyncio.create_task(self.mgr.watch(), name="mcp-watch"),
        ]
        self._unsubscribe = ctx.bus.subscribe(Resumed, self._on_resumed)

    async def _on_resumed(self, _ev: Resumed) -> None:
        if self.mgr is not None:
            await self.mgr.reconnect(all_=True)

    async def stop(self) -> None:
        if self._unsubscribe is not None:
            self._unsubscribe()
        for task in self._tasks:
            if not task.done():
                task.cancel()
                with contextlib.suppress(BaseException):
                    await task
        if self.mgr is not None:
            await self.mgr.close()

    # ----------------------------------------------------------------- commands

    async def on_mcp(self, req: Request, reply: Reply) -> dict[str, Any]:
        assert self.mgr is not None
        action = str(req.arg("action") or "list")
        # Turning a server on approves its reads: loosening, refused from Jarvis's own
        # processes, which could also answer the question on the same socket (plan 2561-2618).
        if action in ("import", "on") and req.peer.from_jarvis:
            raise errors.from_jarvis()
        name = req.arg("name")
        name = str(name) if name else None
        # Questions need a client that shows them (the terminal sends tty=true).
        ask = ReplyAskChannel(reply) if req.tty else None

        async def step(ok: bool, text: str) -> None:
            await reply.step(ok, text)

        if action == "list":
            return manage.list_servers(self.mgr)
        if action == "import":
            return await manage.import_servers(self.mgr, name=name, ask=ask, step=step)
        if action in ("on", "off") and not name:
            raise bad_argument(f"'{action}' needs a server name", "mcp")
        if action == "on":
            assert name is not None
            return await manage.turn_on(self.mgr, name, ask=ask, step=step)
        if action == "off":
            assert name is not None
            return await manage.turn_off(self.mgr, name)
        raise bad_argument(f"unknown action {action!r}", "mcp")

    async def on_rules(self, req: Request, reply: Reply) -> dict[str, Any]:
        """``show`` (default): the rules text and file; ``add`` (text, target): write a
        rule after the user's yes, as voice does with "cria uma regra"."""
        assert self.mgr is not None and self.ctx is not None
        paths = self.ctx.paths
        action = str(req.arg("action") or "show")
        if action == "add":
            if req.peer.from_jarvis:  # rules.md goes into every system prompt
                raise errors.from_jarvis()
            target = req.arg("target")
            saved = await rules.create_rule(paths, str(req.arg("text") or ""), ReplyAskChannel(reply), target=target)
            file = rules.rule_file(paths, target)
            return {"saved": saved, "message": t("mcp.rule.saved" if saved else "mcp.rule.not_saved", file=file)}
        if action != "show":
            raise bad_argument(f"unknown action {action!r}", "rules")
        text = rules.rules_for(paths, app=None, site=None, servers=self.mgr.enabled_names())
        return {"path": str(paths.rules_file), "text": text, "message": text or str(paths.rules_file)}

    # ----------------------------------------------------------------- health

    def status(self) -> SubsystemStatus:
        if self.mgr is None:
            return SubsystemStatus()
        self.mgr.reload()  # one stat(): hand edits of mcp.json show up
        if self.mgr.load_error is not None:
            err = self.mgr.load_error
            return SubsystemStatus(
                Level.ERROR,
                f"{err.what} {err.fix}",
                {"mcps": StatusValue(f"✗ {self.mgr.paths.mcp_file.name}", Level.ERROR)},
            )
        cells: list[str] = []
        problems: list[str] = []
        for name, conn in self.mgr.connections.items():
            if conn.up:
                cells.append(f"✓ {name}")
            elif conn.connecting:
                cells.append(f"… {name} ({t('mcp.status.connecting')})")
            elif conn.error is not None:
                cells.append(f"✗ {name} ({brand.SLUG} mcp on {name})")
                problems.append(f"{conn.error.what} {conn.error.fix}")
            else:
                cells.append(f"… {name} ({t('mcp.status.idle')})")
        if not cells:
            return SubsystemStatus(rows={"mcps": StatusValue(t("mcp.status.none"), Level.OFF)})
        level = Level.WARN if problems else Level.OK
        return SubsystemStatus(level, " ".join(problems), {"mcps": StatusValue("  ".join(cells), level)})

    async def doctor_check(self) -> list[DoctorCheck]:
        if self.mgr is None:
            return []
        self.mgr.reload()
        if self.mgr.load_error is not None:
            err = self.mgr.load_error
            return [DoctorCheck(self.mgr.paths.mcp_file.name, False, err.what, err.fix)]
        checks: list[DoctorCheck] = []
        for name, conn in self.mgr.connections.items():
            label = t("mcp.doctor.name", server=name)
            if conn.up:
                checks.append(DoctorCheck(label, True, f"{len(conn.tools)} tools"))
            elif conn.error is not None and not conn.connecting:
                checks.append(DoctorCheck(label, False, conn.error.what, conn.error.fix))
            else:
                state = t("mcp.status.connecting" if conn.connecting else "mcp.status.idle")
                checks.append(DoctorCheck(label, False, state, f"{brand.SLUG} mcp on {name}"))
        return checks


def create() -> Subsystem:
    return McpService()
