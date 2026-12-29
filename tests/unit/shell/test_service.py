"""The shell subsystem plugs in: backend slot, ``hook`` command, doctor."""

from __future__ import annotations

from collections.abc import Sequence

from linux_jarvis.config import Config
from linux_jarvis.core.events import EventBus, GLibLoop, ThreadLoop
from linux_jarvis.paths import Paths
from linux_jarvis.protocol import PeerInfo
from linux_jarvis.server import CommandRegistry, Request
from linux_jarvis.shell import service
from linux_jarvis.shell.terminal import DryLauncher, Tmux
from linux_jarvis.subsystem import DaemonContext
from linux_jarvis.tools.backends import Backends


class Clicks:
    def __init__(self) -> None:
        self.shown: list[str] = []

    async def notify(self, title: str, body: str) -> None:
        self.shown.append(title)

    async def choose(self, title: str, body: str, options: Sequence[str], *, timeout: float) -> str | None:
        self.shown.append(body)
        return options[1]  # Deny


async def test_start_registers_backend_and_hook(jpaths: Paths) -> None:
    ctx = DaemonContext(
        paths=jpaths,
        config=Config(jpaths.config_file, None),
        bus=EventBus(),
        commands=CommandRegistry(),
        glib=GLibLoop(),
        audio_loop=ThreadLoop("audio"),
        backends=Backends(),
    )
    clicks = Clicks()
    svc = service.ShellService(launcher=DryLauncher(), notifier=clicks, tmux=Tmux("x", binary="/nonexistent/tmux"))
    await svc.start(ctx)
    assert ctx.backends.is_built("shell") and "hook" in ctx.commands.names()
    handler = ctx.commands.get("hook")
    assert handler is not None
    peer = PeerInfo(pid=1, uid=0, gid=0, cgroup="", from_jarvis=False)
    req = Request(
        "hook",
        {"event": "permission", "terminal": "t1", "payload": {"tool_name": "Bash", "tool_input": {"command": "ls"}}},
        peer,
    )
    data = await handler(req, None)  # type: ignore[arg-type]
    assert '"behavior": "deny"' in data["stdout"] and clicks.shown == ["?\nls"]
    checks = {c.name: c.ok for c in await svc.doctor_check()}
    assert checks["Visible terminals (tmux)"] is False
    assert "Read-only box for commands (bubblewrap)" in checks
    await svc.stop()


def test_create_returns_the_subsystem() -> None:
    assert service.create().name == "shell"
