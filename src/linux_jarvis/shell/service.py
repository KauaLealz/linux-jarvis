"""Shell subsystem: the ``run`` backend, visible terminals and Claude Code hooks (K06).

Registers the ``shell`` backend slot and the ``hook`` socket command (sent by the
hidden ``jarvis _hook``). Plan 2019-2084.
"""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from linux_jarvis import brand, errors, i18n
from linux_jarvis.core.events import CancelToken
from linux_jarvis.paths import Paths
from linux_jarvis.policy.apps import read_only_paths
from linux_jarvis.server import Reply, Request
from linux_jarvis.shell import claude_code, commands, effects, sandbox
from linux_jarvis.shell.api import CommandOutput, CommandPlan, TerminalAction, TerminalState, TerminalView
from linux_jarvis.shell.notify import DesktopNotifications, Notifier
from linux_jarvis.shell.terminal import (
    Launcher,
    SystemdLauncher,
    Terminal,
    TerminalManager,
    Tmux,
    default_cwd,
    terminal_app,
)
from linux_jarvis.subsystem import DaemonContext, DoctorCheck, Level, Subsystem, SubsystemStatus

log = logging.getLogger(__name__)

i18n.register(
    "shell.service",
    {
        "en": {
            "shell.doctor.box": "Read-only box for commands (bubblewrap)",
            "shell.doctor.box.missing": "Without it, {name} runs no command at all.",
            "shell.doctor.box.fix": "sudo apt install bubblewrap",
            "shell.doctor.box.blocked": "bwrap is installed but cannot create the box: {detail}",
            "shell.doctor.box.blocked_fix": "On Ubuntu, AppArmor must allow bwrap (the installer adds the profile).",
            "shell.doctor.tmux": "Visible terminals (tmux)",
            "shell.doctor.tmux.missing": "Without it, long tasks and Claude Code cannot open a terminal.",
            "shell.doctor.tmux.fix": "sudo apt install tmux",
            "shell.doctor.app": "Terminal app",
            "shell.doctor.app.missing": "No terminal app to show the terminals in.",
            "shell.doctor.app.fix": "sudo apt install ptyxis",
            "shell.doctor.trash": "Trash (gio)",
            "shell.doctor.trash.missing": "Without gio, deleting cannot go to the trash.",
            "shell.doctor.trash.fix": "sudo apt install libglib2.0-bin",
            "shell.doctor.claude": "Claude Code for coding tasks",
            "shell.doctor.claude.missing": "Coding requests need the claude command.",
            "shell.doctor.claude.fix": "Install Claude Code: https://claude.com/claude-code",
            "shell.status.no_box": "commands are off: bubblewrap is missing",
            "shell.hint.readonly": "the read-only box blocks writes; run again with changes=true to write",
            "shell.hint.network": "the read-only box has no network; run again with changes=true to use it",
            "shell.hint.exclude_start": (
                "--exclude-dir also skipped the start folder '.', so nothing was searched; "
                "search from the folder's full path (~ or /home/...) or use --exclude-dir='.?*'"
            ),
            "shell.cc_busy.what": "Claude Code in terminal {id} is {state}, so nothing was typed into it",
            "shell.cc_busy.fix": (
                "Only the user answers Claude Code's questions (notification buttons or the terminal). "
                "Wait for the terminal to be idle, then send again."
            ),
        },
        "pt": {
            "shell.doctor.box": "Caixa de leitura dos comandos (bubblewrap)",
            "shell.doctor.box.missing": "Sem ela, o {name} não roda nenhum comando.",
            "shell.doctor.box.fix": "sudo apt install bubblewrap",
            "shell.doctor.box.blocked": "o bwrap está instalado, mas não consegue criar a caixa: {detail}",
            "shell.doctor.box.blocked_fix": (
                "No Ubuntu, o AppArmor precisa liberar o bwrap (o instalador adiciona o perfil)."
            ),
            "shell.doctor.tmux": "Terminais visíveis (tmux)",
            "shell.doctor.tmux.missing": "Sem ele, tarefas longas e o Claude Code não abrem terminal.",
            "shell.doctor.tmux.fix": "sudo apt install tmux",
            "shell.doctor.app": "App de terminal",
            "shell.doctor.app.missing": "Não há app de terminal para mostrar os terminais.",
            "shell.doctor.app.fix": "sudo apt install ptyxis",
            "shell.doctor.trash": "Lixeira (gio)",
            "shell.doctor.trash.missing": "Sem o gio, apagar não vai para a lixeira.",
            "shell.doctor.trash.fix": "sudo apt install libglib2.0-bin",
            "shell.doctor.claude": "Claude Code para programação",
            "shell.doctor.claude.missing": "Pedidos de programação precisam do comando claude.",
            "shell.doctor.claude.fix": "Instale o Claude Code: https://claude.com/claude-code",
            "shell.status.no_box": "comandos desligados: falta o bubblewrap",
            "shell.hint.readonly": "the read-only box blocks writes; run again with changes=true to write",
            "shell.hint.network": "the read-only box has no network; run again with changes=true to use it",
            "shell.hint.exclude_start": (
                "--exclude-dir also skipped the start folder '.', so nothing was searched; "
                "search from the folder's full path (~ or /home/...) or use --exclude-dir='.?*'"
            ),
            "shell.cc_busy.what": "o Claude Code no terminal {id} está {state}, então nada foi digitado nele",
            "shell.cc_busy.fix": (
                "Só o usuário responde às perguntas do Claude Code (botões da notificação ou o terminal). "
                "Espere o terminal ficar parado e envie de novo."
            ),
        },
    },
)

#: Output hints for Claude (English: they go to the model, not the user).
_READONLY_MARKS = ("Read-only file system", "Sistema de arquivos somente leitura")
_NETWORK_MARKS = ("Could not resolve host", "Network is unreachable", "Temporary failure in name resolution")

MemoryLookup = Callable[[str], Awaitable[list[str]]]


async def _no_memory(_: str) -> list[str]:
    return []


class ShellImpl:
    """``ShellBackend`` (shell/api.py)."""

    def __init__(
        self,
        paths: Paths,
        terminals: TerminalManager,
        *,
        memory: MemoryLookup = _no_memory,
        home: Path | None = None,
    ) -> None:
        self.paths = paths
        self.terminals = terminals
        self.memory = memory
        self.home = home or Path.home()

    def _cwd(self, cwd: str | None) -> Path:
        path = Path(default_cwd(cwd))
        if not path.is_absolute():
            path = self.home / path
        return path

    def classify(self, command: str, *, changes: bool, cwd: str | None) -> CommandPlan:
        c = commands.classify(
            command,
            changes=changes,
            cwd=self._cwd(cwd),
            home=self.home,
            config_dir=self.paths.config_dir,
            read_only=read_only_paths(self.paths),
        )
        return CommandPlan(c.command, c.category, c.sandboxed, note=c.note, touches=c.touches)

    async def run(self, plan: CommandPlan, *, cwd: str | None, timeout: float, cancel: CancelToken) -> CommandOutput:
        where = self._cwd(cwd)
        if not where.is_dir():
            raise errors.JarvisError(
                i18n.t("shell.folder_missing.what", path=where),
                i18n.t("shell.folder_missing.fix"),
                code="shell_folder_missing",
            )
        split = commands.split_system_pipe(plan.command)
        undo = None
        if plan.sandboxed:
            units = commands.system_units(plan.command)
            if units is not None:
                res = await self._run_units(units, cwd=where, timeout=timeout, cancel=cancel)
            else:
                box = sandbox.read_box(plan.command, cwd=where, home=self.home, env=os.environ)
                env = sandbox.box_env(os.environ)
                res = await sandbox.execute(box, cwd=where, timeout=timeout, cancel=cancel, env=env)
            res.output = self._hints(res, plan.command)
        elif split is not None and not split[1]:
            res = await sandbox.execute(split[0], cwd=where, timeout=timeout, cancel=cancel)
        else:
            protected = commands.autorun_paths(self.home, self.paths.config_dir, *read_only_paths(self.paths))
            touched = [Path(p) for p in plan.touches] + [where]
            protected += commands.git_hooks_for(touched)
            prep = await effects.prepare(plan.command, cwd=where, home=self.home, undo_root=self.paths.undo_dir)
            box = sandbox.write_box(plan.command, cwd=where, protected=[p for p in protected if not _git_config(p)])
            res = await sandbox.execute(box, cwd=where, timeout=timeout, cancel=cancel)
            checks = await effects.check(prep)
            if checks:
                head = res.output.rstrip("\n") + "\n" if res.output.strip() else ""
                res.output = head + "\n".join(f"check: {line}" for line in checks)
            undo = prep.undo(res.exit_code == 0)
        return CommandOutput(res.exit_code, res.output, timed_out=res.timed_out, cancelled=res.cancelled, undo=undo)

    async def _run_units(
        self, units: list[commands.Unit], *, cwd: Path, timeout: float, cancel: CancelToken
    ) -> sandbox.Execution:
        """A read-only line split by ``commands.system_units``: each system query outside
        the box, everything else in it, with bash's ``;``/``&&``/``||`` rules and one
        time limit for the whole line."""
        env = sandbox.box_env(os.environ)
        deadline = time.monotonic() + timeout
        status: int | None = 0
        output: list[str] = []
        for unit in units:
            if (unit.op == "&&" and status != 0) or (unit.op == "||" and status == 0):
                continue  # skipped: the status stays, as in bash
            left = deadline - time.monotonic()
            if left <= 0:
                return sandbox.Execution(None, "".join(output), timed_out=True)
            if unit.query is None:
                box = sandbox.read_box(unit.rest, cwd=cwd, home=self.home, env=os.environ)
                res = await sandbox.execute(box, cwd=cwd, timeout=left, cancel=cancel, env=env)
            elif unit.rest:
                box = sandbox.read_box(unit.rest, cwd=cwd, home=self.home, env=os.environ)
                res = await sandbox.execute_pipe(unit.query, box, cwd=cwd, timeout=left, cancel=cancel, env=env)
            else:
                res = await sandbox.execute(unit.query, cwd=cwd, timeout=left, cancel=cancel)
            output.append(res.output)
            if res.timed_out or res.cancelled:
                return sandbox.Execution(None, "".join(output), timed_out=res.timed_out, cancelled=res.cancelled)
            status = res.exit_code
        return sandbox.Execution(status, "".join(output))

    @staticmethod
    def _hints(res: sandbox.Execution, command: str) -> str:
        if commands.grep_skips_start(command):
            # Such a grep never searches, whatever the line's exit code (a later
            # ``; find ...`` ends it with 0: acceptance-2, task 1).
            return res.output.rstrip("\n") + f"\nhint: {i18n.t('shell.hint.exclude_start')}"
        if res.exit_code in (0, None):
            return res.output
        out = res.output.rstrip("\n")
        if any(m in out for m in _READONLY_MARKS):
            out += f"\nhint: {i18n.t('shell.hint.readonly')}"
        elif any(m in out for m in _NETWORK_MARKS):
            out += f"\nhint: {i18n.t('shell.hint.network')}"
        return out

    async def terminal(
        self,
        action: TerminalAction,
        *,
        id: str | None,
        command: str | None,
        cwd: str | None,
        cancel: CancelToken,
    ) -> TerminalView | list[TerminalView]:
        if action == "list":
            return await self.terminals.list()
        if action == "open":
            where = str(self._cwd(cwd))
            if command and claude_code.is_claude(command):
                return await self._open_claude(command, where)
            return await self.terminals.open(command, where)
        if not id:
            raise errors.bad_argument(f"{action} needs the terminal id", "terminal")
        if action == "send":
            self._check_claude_ready(id)
            return await self.terminals.send(id, command or "")
        if action == "read":
            return await self.terminals.read(id)
        if action == "close":
            return await self.terminals.close(id)
        raise errors.bad_argument(f"unknown action {action}", "terminal")

    def _check_claude_ready(self, tid: str) -> None:
        """D2: Jarvis never answers Claude Code's permission dialog. Typing text plus
        Enter into it would pick the highlighted "Yes", so a Claude Code terminal only
        takes text while it waits for a new prompt."""
        term = self.terminals.terminals.get(tid)
        if term is None or not term.claude:
            return
        if term.state != TerminalState.IDLE or term.hook_state not in (None, TerminalState.IDLE):
            raise errors.JarvisError(
                i18n.t("shell.cc_busy.what", id=tid, state=term.state.value),
                i18n.t("shell.cc_busy.fix"),
                code="shell_cc_busy",
            )

    async def _open_claude(self, command: str, where: str) -> TerminalView:
        """D1: open the project, start Claude Code with the hooks and a brief."""
        project = os.path.basename(where.rstrip("/"))
        try:
            notes = await self.memory(project)
        except Exception:
            log.warning("memory lookup for the brief failed", exc_info=True)
            notes = []
        view = await self.terminals.open(None, where, claude=True)
        line = claude_code.launch_line(command, terminal_id=view.id, runtime_dir=self.paths.runtime_dir, memories=notes)
        return await self.terminals.send(view.id, line)


def _git_config(p: Path) -> bool:
    """``.git/config`` is classified (sensitive) but not mounted read-only: ``git push -u``
    and ``git fetch`` write it."""
    return p.name == "config" and p.parent.name == ".git"


def _jarvis_env() -> dict[str, str]:
    """What the terminals need to reach this daemon from ``jarvis _hook``."""
    home = os.environ.get(brand.env("HOME"))
    return {brand.env("HOME"): home} if home else {}


def memory_lookup(ctx: DaemonContext) -> MemoryLookup:
    async def lookup(project: str) -> list[str]:
        if not project or not ctx.backends.is_built("memory"):
            return []
        items = await ctx.backends.memory.recall(project, kind=None, limit=claude_code.MEMORY_ITEMS)
        return [i.body for i in items]

    return lookup


class ShellService(Subsystem):
    name = "shell"

    def __init__(
        self,
        *,
        launcher: Launcher | None = None,
        notifier: Notifier | None = None,
        tmux: Tmux | None = None,
    ) -> None:
        self.launcher = launcher or SystemdLauncher()
        self.notifier = notifier or DesktopNotifications()
        self.tmux = tmux or Tmux(brand.TMUX_SOCKET)
        self.terminals: TerminalManager | None = None
        self.hooks: claude_code.HookHandler | None = None
        self.ctx: DaemonContext | None = None
        self._tasks: set[asyncio.Future[None]] = set()

    async def start(self, ctx: DaemonContext) -> None:
        self.ctx = ctx
        self.terminals = TerminalManager(self.tmux, self.launcher, ctx.bus.post, env=_jarvis_env())
        self.terminals.on_change.append(self._claude_exited)
        self.hooks = claude_code.HookHandler(self.notifier, ctx.bus.post, self.terminals.hook)
        impl = ShellImpl(ctx.paths, self.terminals, memory=memory_lookup(ctx))
        ctx.backends.register("shell", impl)
        ctx.commands.add("hook", self.on_hook)
        try:
            await self.terminals.start()
        except errors.JarvisError as exc:
            log.warning("terminals not picked up: %s", exc.what)

    async def stop(self) -> None:
        if self.terminals is not None:
            await self.terminals.stop()

    async def on_hook(self, req: Request, reply: Reply) -> dict[str, Any]:
        assert self.hooks is not None
        payload = req.arg("payload") or {}
        terminal = req.arg("terminal")
        return await self.hooks.handle(
            str(req.arg("event") or ""), payload if isinstance(payload, dict) else {}, terminal or None
        )

    def _claude_exited(self, term: Terminal, previous: TerminalState) -> None:
        """Claude Code left its terminal without a Stop: tell the user (D2, "falha")."""
        if not term.claude or term.state != TerminalState.IDLE or previous == TerminalState.IDLE:
            return
        if term.last_hook == "Stop":
            return
        project = os.path.basename(term.cwd.rstrip("/"))
        self._tasks.add(
            task := asyncio.ensure_future(
                self.notifier.notify(
                    i18n.t("shell.cc.exited.title"), i18n.t("shell.cc.exited.body", project=project, id=term.id)
                )
            )
        )
        task.add_done_callback(self._tasks.discard)
        term.claude = False

    def status(self) -> SubsystemStatus:
        if sandbox.bwrap_path() is None:
            return SubsystemStatus(Level.ERROR, i18n.t("shell.status.no_box"))
        return SubsystemStatus()

    async def doctor_check(self) -> list[DoctorCheck]:
        checks: list[DoctorCheck] = []
        name = i18n.t("shell.doctor.box")
        if sandbox.bwrap_path() is None:
            checks.append(DoctorCheck(name, False, i18n.t("shell.doctor.box.missing"), i18n.t("shell.doctor.box.fix")))
        else:
            box = sandbox.read_box("true", cwd=Path("/"), home=Path.home(), env={})
            res = await sandbox.execute(box, cwd=Path("/"), timeout=3.0, cancel=CancelToken())
            if res.exit_code == 0:
                checks.append(DoctorCheck(name, True))
            else:
                checks.append(
                    DoctorCheck(
                        name,
                        False,
                        i18n.t("shell.doctor.box.blocked", detail=res.output.strip()[:200]),
                        i18n.t("shell.doctor.box.blocked_fix"),
                    )
                )
        for key, ok in (
            ("tmux", self.tmux.installed()),
            ("app", terminal_app() is not None),
            ("trash", shutil.which("gio") is not None),
            ("claude", shutil.which("claude") is not None),
        ):
            checks.append(
                DoctorCheck(
                    i18n.t(f"shell.doctor.{key}"),
                    ok,
                    "" if ok else i18n.t(f"shell.doctor.{key}.missing"),
                    "" if ok else i18n.t(f"shell.doctor.{key}.fix"),
                )
            )
        return checks


def create() -> Subsystem:
    return ShellService()
