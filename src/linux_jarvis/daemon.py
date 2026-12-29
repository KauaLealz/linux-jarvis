"""jarvisd: ``python -m linux_jarvis.daemon`` (systemd user service, Type=notify).

Starts the three loops (core asyncio loop here, GLib thread, audio thread), the
socket server, then every subsystem of ``SUBSYSTEMS`` in order. A subsystem that is
not built yet or fails to start is reported and the daemon keeps running (plan B).
Sends READY=1 when started, pings the systemd watchdog while the core loop and the
GLib thread both answer, and stops cleanly on SIGTERM/SIGINT or ``jarvis quit``.

Environment:
    JARVIS_HOME        put config/data/state/runtime under one directory (tests)
    JARVIS_SUBSYSTEMS  "none" or a comma list of names to start (default: all)
    JARVIS_DEBUG       "1" for debug logging
    JARVIS_INSTALL_ROOT  moves the install root (~/.local/share/linux-jarvis) for tests
                       and installer dry runs (read by setup)

Posts ``DaemonReady`` once every subsystem of the list was tried (schedule waits for it
before delivering reminders missed while the PC was off).

Owner: foundation (K02). Modules plug in through subsystem.py, never by editing this file.
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib
import json
import logging
import logging.handlers
import os
import signal
import socket
import sys
import time
from typing import Any

from linux_jarvis import brand, errors, i18n, paths
from linux_jarvis.config import Config
from linux_jarvis.core.events import (
    DaemonReady,
    EventBus,
    GLibLoop,
    MuteRequested,
    ShutdownRequested,
    StopRequested,
    SubsystemStateChanged,
    ThreadLoop,
)
from linux_jarvis.server import CommandRegistry, Reply, Request, SocketServer
from linux_jarvis.subsystem import (
    DaemonContext,
    DoctorCheck,
    Subsystem,
    SubsystemRecord,
    SubsystemState,
)
from linux_jarvis.tools import runtime as tools_runtime
from linux_jarvis.tools.backends import Backends

log = logging.getLogger("linux_jarvis.daemon")

#: Fixed import list, in start order (stop runs in reverse). Each module must define
#: ``create() -> Subsystem``. Policy first (tools need it), core near the end (it
#: opens Claude sessions that use every tool).
SUBSYSTEMS: tuple[tuple[str, str], ...] = (
    ("policy", "linux_jarvis.policy.service"),
    ("memory", "linux_jarvis.memory.service"),
    ("schedule", "linux_jarvis.schedule.service"),
    ("shell", "linux_jarvis.shell.service"),
    ("desktop", "linux_jarvis.desktop.service"),
    ("integrations.vault", "linux_jarvis.integrations.vault.service"),
    ("integrations.browser", "linux_jarvis.integrations.browser.service"),
    ("integrations.mcp", "linux_jarvis.integrations.mcp.service"),
    ("audio.capture", "linux_jarvis.audio.capture.service"),
    ("voice", "linux_jarvis.audio.service"),
    ("watch", "linux_jarvis.watch.service"),
    ("core", "linux_jarvis.core.service"),
    ("setup", "linux_jarvis.setup.service"),
    ("tray", "linux_jarvis.tray.service"),
)

START_TIMEOUT = 15.0  # a subsystem's start() must return in time; heavy work goes to the background
STOP_TIMEOUT = 5.0


def version() -> str:
    try:
        from importlib.metadata import version as _v

        return _v(brand.DIST)
    except Exception:
        return "dev"


# --------------------------------------------------------------------------- systemd


def sd_notify(state: str) -> bool:
    """sd_notify(3) without libsystemd: a datagram to $NOTIFY_SOCKET. False outside systemd."""
    addr = os.environ.get("NOTIFY_SOCKET")
    if not addr:
        return False
    if addr.startswith("@"):
        addr = "\0" + addr[1:]
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM | socket.SOCK_CLOEXEC) as sock:
            sock.connect(addr)
            sock.sendall(state.encode())
        return True
    except OSError:
        return False


def watchdog_interval() -> float | None:
    """Half of WatchdogSec, when systemd asked for pings for this process."""
    usec = os.environ.get("WATCHDOG_USEC")
    pid = os.environ.get("WATCHDOG_PID")
    if not usec or (pid and pid != str(os.getpid())):
        return None
    try:
        return int(usec) / 2_000_000
    except ValueError:
        return None


# --------------------------------------------------------------------------- logging


class JsonFormatter(logging.Formatter):
    """One JSON line per event. Never put screen text or speech in a log message."""

    def format(self, record: logging.LogRecord) -> str:
        data: dict[str, Any] = {
            "at": round(record.created, 3),
            "level": record.levelname.lower(),
            "logger": record.name,
            "msg": record.getMessage(),
        }
        if record.exc_info:
            data["exc"] = self.formatException(record.exc_info)
        return json.dumps(data, ensure_ascii=False)


def setup_logging(p: paths.Paths) -> None:
    root = logging.getLogger()
    root.setLevel(logging.DEBUG if os.environ.get(brand.env("DEBUG")) == "1" else logging.INFO)
    fmt = JsonFormatter()
    stderr = logging.StreamHandler(sys.stderr)
    stderr.setFormatter(fmt)
    root.addHandler(stderr)
    try:
        p.log_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        fh = logging.handlers.TimedRotatingFileHandler(
            p.log_dir / "daemon.jsonl", when="midnight", backupCount=7, encoding="utf-8"
        )
        fh.setFormatter(fmt)
        root.addHandler(fh)
    except OSError:
        log.warning("cannot write the technical log in %s", p.log_dir)


# --------------------------------------------------------------------------- daemon


class Daemon:
    def __init__(self, p: paths.Paths | None = None) -> None:
        self.paths = (p or paths.resolve()).ensure()
        self.config_problem: str = ""
        try:
            config = Config.load(self.paths.config_file)
        except errors.JarvisError as exc:
            # Plan B: run with defaults and report it in status/doctor.
            self.config_problem = exc.what
            config = Config(self.paths.config_file, None)
        i18n.set_language(config.get("language"))
        self.ctx = DaemonContext(
            paths=self.paths,
            config=config,
            bus=EventBus(),
            commands=CommandRegistry(),
            glib=GLibLoop(),
            audio_loop=ThreadLoop("audio"),
            backends=Backends(),
        )
        self.server = SocketServer(self.paths.socket, self.ctx.commands)
        self._shutdown = asyncio.Event()
        self._started: list[SubsystemRecord] = []

    # ----------------------------------------------------------------- lifecycle

    async def run(self) -> int:
        loop = asyncio.get_running_loop()
        self.ctx.bus.bind(loop)
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, self.request_shutdown, f"signal {sig.name}")
        self.ctx.glib.start()
        self.ctx.audio_loop.start()
        tools_runtime.install(self.ctx)
        self._register_builtins()
        try:
            await self.server.start()
        except errors.JarvisError as exc:
            log.error("%s %s", exc.what, exc.fix)
            self._stop_threads()
            return 1
        log.info("listening on %s (pid %s)", self.paths.socket, os.getpid())
        await self._start_subsystems()
        running = sum(r.state == SubsystemState.RUNNING for r in self.ctx.subsystems.values())
        sd_notify(f"READY=1\nSTATUS={running} subsystems running")
        log.info("ready: %s subsystems running", running)
        watchdog = asyncio.ensure_future(self._watchdog())
        try:
            await self._shutdown.wait()
        finally:
            sd_notify("STOPPING=1")
            watchdog.cancel()
            await self._stop_subsystems()
            await self.server.close()
            self._stop_threads()
            tools_runtime.install(None)
            log.info("stopped")
        return 0

    def request_shutdown(self, reason: str = "") -> None:
        if not self._shutdown.is_set():
            log.info("shutting down (%s)", reason)
            self.ctx.bus.post(ShutdownRequested(reason=reason))
            self._shutdown.set()

    def _stop_threads(self) -> None:
        self.ctx.audio_loop.stop()
        self.ctx.glib.stop()

    async def _watchdog(self) -> None:
        interval = watchdog_interval()
        if interval is None:
            return
        while True:
            await asyncio.sleep(interval)
            # A hung GLib thread means a hung desktop module: let systemd restart us.
            if await self.ctx.glib.ping(timeout=min(interval, 5.0)):
                sd_notify("WATCHDOG=1")
            else:
                log.error("GLib thread did not answer; skipping watchdog ping")

    # ----------------------------------------------------------------- subsystems

    def _selected(self) -> tuple[tuple[str, str], ...]:
        choice = os.environ.get(brand.env("SUBSYSTEMS"), "").strip()
        if not choice:
            return SUBSYSTEMS
        if choice == "none":
            return ()
        wanted = {c.strip() for c in choice.split(",")}
        return tuple(s for s in SUBSYSTEMS if s[0] in wanted)

    def _set_state(self, rec: SubsystemRecord, state: SubsystemState, error: str = "") -> None:
        rec.state, rec.error = state, error
        self.ctx.bus.post(SubsystemStateChanged(name=rec.name, state=state.value, detail=error))

    async def _start_subsystems(self) -> None:
        for name, module in SUBSYSTEMS:
            self.ctx.subsystems[name] = SubsystemRecord(name, module, SubsystemState.NOT_BUILT)
        for name, module in self._selected():
            rec = self.ctx.subsystems[name]
            try:
                mod = importlib.import_module(module)
            except ModuleNotFoundError as exc:
                if exc.name and module.startswith(exc.name):
                    log.info("subsystem %s not built yet", name)
                    continue
                log.exception("subsystem %s failed to import", name)
                self._set_state(rec, SubsystemState.FAILED, f"import: {exc}")
                continue
            except Exception as exc:
                log.exception("subsystem %s failed to import", name)
                self._set_state(rec, SubsystemState.FAILED, f"import: {type(exc).__name__}: {exc}")
                continue
            try:
                instance = mod.create()
                if not isinstance(instance, Subsystem):
                    raise TypeError(f"{module}.create() did not return a Subsystem")
                rec.instance = instance
                self._set_state(rec, SubsystemState.STARTING)
                await asyncio.wait_for(instance.start(self.ctx), START_TIMEOUT)
            except Exception as exc:
                log.exception("subsystem %s failed to start", name)
                self._set_state(rec, SubsystemState.FAILED, f"{type(exc).__name__}: {exc}")
                continue
            self._set_state(rec, SubsystemState.RUNNING)
            self._started.append(rec)
        self.ctx.bus.post(DaemonReady())

    async def _stop_subsystems(self) -> None:
        for rec in reversed(self._started):
            if rec.instance is None:
                continue
            try:
                await asyncio.wait_for(rec.instance.stop(), STOP_TIMEOUT)
                rec.state = SubsystemState.STOPPED
            except Exception:
                log.exception("subsystem %s failed to stop", rec.name)
        self._started.clear()

    # ----------------------------------------------------------------- builtins

    def _register_builtins(self) -> None:
        add = self.ctx.commands.add
        add("ping", self._cmd_ping)
        add("status", self._cmd_status)
        add("quit", self._cmd_quit)
        add("stop", self._cmd_stop)
        add("mute", self._cmd_mute)
        add("doctor", self._cmd_doctor)

    async def _cmd_ping(self, req: Request, reply: Reply) -> dict[str, Any]:
        return {"pid": os.getpid(), "version": version(), "uptime": time.time() - self.ctx.started_at}

    async def _cmd_stop(self, req: Request, reply: Reply) -> dict[str, Any]:
        current = self.ctx.current_request()
        if current is not None:
            current.cancel.cancel("stop")
        self.ctx.bus.post(StopRequested(source=str(req.arg("source", "cli"))))
        return {"stopped": True}

    async def _cmd_mute(self, req: Request, reply: Reply) -> dict[str, Any]:
        on = bool(req.arg("on", True))
        self.ctx.bus.post(MuteRequested(on=on, source=str(req.arg("source", "cli"))))
        return {"muted": on}

    async def _cmd_quit(self, req: Request, reply: Reply) -> dict[str, Any]:
        asyncio.get_running_loop().call_later(0.05, self.request_shutdown, "jarvis quit")
        return {"quitting": True}

    def status_data(self) -> dict[str, Any]:
        rows: dict[str, Any] = {}
        today: dict[str, int] = {}
        subs: dict[str, Any] = {}
        for name, rec in self.ctx.subsystems.items():
            entry: dict[str, Any] = {"state": rec.state.value}
            if rec.error:
                entry["error"] = rec.error
            if rec.instance is not None and rec.state == SubsystemState.RUNNING:
                try:
                    st = rec.instance.status()
                    entry["level"] = st.level.value
                    if st.summary:
                        entry["summary"] = st.summary
                    for key, value in st.rows.items():
                        rows[key] = {"text": value.text, "level": value.level.value}
                    for key, n in st.today.items():
                        today[key] = today.get(key, 0) + int(n)
                except Exception as exc:
                    log.exception("status of %s failed", name)
                    entry["level"] = "error"
                    entry["summary"] = f"status failed: {type(exc).__name__}"
            subs[name] = entry
        interval = self.ctx.config.get("watch.interval")
        watch_running = self.ctx.subsystems.get("watch")
        return {
            "pid": os.getpid(),
            "version": version(),
            "uptime": time.time() - self.ctx.started_at,
            "rows": rows,
            "today": today,
            "subsystems": subs,
            "watch_interval": interval
            if watch_running and watch_running.state == SubsystemState.RUNNING and interval != "off"
            else None,
            "config_problem": self.config_problem or None,
        }

    async def _cmd_status(self, req: Request, reply: Reply) -> dict[str, Any]:
        return self.status_data()

    async def _cmd_doctor(self, req: Request, reply: Reply) -> dict[str, Any]:
        fix = req.arg("fix")
        if isinstance(fix, str) and ":" in fix:
            sub_name, check = fix.split(":", 1)
            rec = self.ctx.subsystems.get(sub_name)
            if rec is None or rec.instance is None:
                raise errors.bad_argument(f"unknown subsystem {sub_name}", "doctor")
            result = await rec.instance.fix(check)
            return {"checks": [self._check_dict(sub_name, result)]}
        checks: list[dict[str, Any]] = [
            self._check_dict("daemon", DoctorCheck(i18n.t("doctor.service"), True, str(self.paths.socket)))
        ]
        if self.config_problem:
            checks.append(
                self._check_dict(
                    "daemon",
                    DoctorCheck(
                        "config.toml", False, self.config_problem, errors.config_invalid("", self.paths.config_file).fix
                    ),
                )
            )
        for name, rec in self.ctx.subsystems.items():
            if rec.state == SubsystemState.FAILED:
                checks.append(self._check_dict(name, DoctorCheck(name, False, rec.error, errors.internal("").fix)))
                continue
            if rec.instance is None or rec.state != SubsystemState.RUNNING:
                continue
            try:
                for check in await asyncio.wait_for(rec.instance.doctor_check(), 10):
                    checks.append(self._check_dict(name, check))
            except Exception as exc:
                checks.append(self._check_dict(name, DoctorCheck(name, False, f"check failed: {exc}")))
        not_built = [n for n, r in self.ctx.subsystems.items() if r.state == SubsystemState.NOT_BUILT]
        return {"checks": checks, "not_built": not_built}

    @staticmethod
    def _check_dict(subsystem: str, check: DoctorCheck) -> dict[str, Any]:
        return {
            "subsystem": subsystem,
            "name": check.name,
            "ok": check.ok,
            "detail": check.detail,
            "fix": check.fix,
            "fixable": check.fixable,
        }


def main() -> int:
    p = paths.resolve()
    setup_logging(p)
    with contextlib.suppress(Exception):
        os.umask(0o077)
    try:
        return asyncio.run(Daemon(p).run())
    except Exception:
        log.exception("daemon crashed")
        return 1


if __name__ == "__main__":
    sys.exit(main())
