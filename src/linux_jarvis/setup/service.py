"""The setup subsystem: first analysis, system checks and the doctor report (K05, K28).

Socket commands (``server.KNOWN_COMMANDS``):

* ``setup`` -> ``{"analysis": {...}, "voice": "Antonio", "first_run": bool}``. Runs the
  first analysis (GLib parts on ``ctx.glib``, the rest on worker threads) and caches it in
  ``$state/analysis.json``. ``refresh=false`` returns the cached copy when there is one.
* ``doctor_report`` -> ``{"path": "..."}``: every subsystem's checks, states and the last
  log problems, without personal data (no free text from other modules; see doctor.py).

At start, when the system changed since the cached analysis (an Ubuntu update: release,
kernel or GNOME Shell), the analysis runs again by itself (plan 254-256).
Owner: setup.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as dist_version
from pathlib import Path
from typing import Any

from linux_jarvis import brand, i18n
from linux_jarvis.server import Reply, Request
from linux_jarvis.setup import analysis, doctor
from linux_jarvis.subsystem import DaemonContext, DoctorCheck, Subsystem, SubsystemState

log = logging.getLogger(__name__)

GIO_TIMEOUT = 4.0  # the GLib part of the analysis (inside the 5 s budget)
CHECKS_TIMEOUT = 10.0


def cache_file(state_dir: Path) -> Path:
    return state_dir / "analysis.json"


def load_cached(state_dir: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(cache_file(state_dir).read_text())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and data.get("version") == analysis.SCHEMA_VERSION else None


def save_cached(state_dir: Path, data: dict[str, Any]) -> None:
    state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = cache_file(state_dir).with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False)
    tmp.replace(cache_file(state_dir))


def jarvis_version() -> str:
    try:
        return dist_version(brand.DIST)
    except PackageNotFoundError:
        return "dev"


class SetupSubsystem(Subsystem):
    name = "setup"

    def __init__(self, probe: doctor.Probe | None = None) -> None:
        self.ctx: DaemonContext | None = None
        self.probe = probe or doctor.Probe()
        self._fix_keys: dict[str, str] = {}
        self._task: asyncio.Task[None] | None = None
        self._lock = asyncio.Lock()
        self.last_seconds: float | None = None

    async def start(self, ctx: DaemonContext) -> None:
        self.ctx = ctx
        ctx.commands.add("setup", self.on_setup)
        ctx.commands.add("doctor_report", self.on_report)
        self._task = asyncio.ensure_future(self.recheck_after_update())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task

    # ----------------------------------------------------------------- analysis

    def _run_gio(self, fn: Any) -> Any:
        assert self.ctx is not None
        if not self.ctx.glib.running:
            return fn()
        return self.ctx.glib.call_sync(fn, timeout=GIO_TIMEOUT)

    async def analyze(self) -> dict[str, Any]:
        assert self.ctx is not None
        async with self._lock:
            data = await asyncio.to_thread(analysis.analyze, None, run_gio=self._run_gio)
            self.last_seconds = data.get("seconds")
            save_cached(self.ctx.paths.state_dir, data)
            log.info("first analysis: %s apps in %.3f s", len(data.get("apps", [])), data.get("seconds", 0))
            return data

    async def recheck_after_update(self) -> None:
        assert self.ctx is not None
        cached = load_cached(self.ctx.paths.state_dir)
        if cached is None:
            return  # never analysed: the first run (``jarvis``) does it with the user watching
        if cached.get("fingerprint") == analysis.fingerprint():
            return
        log.info("the system changed since the last analysis; running it again")
        try:
            await self.analyze()
        except Exception:
            log.exception("analysis after a system update failed")

    async def on_setup(self, req: Request, reply: Reply) -> dict[str, Any]:
        assert self.ctx is not None
        data = None if req.arg("refresh", True) else load_cached(self.ctx.paths.state_dir)
        if data is None:
            data = await self.analyze()
        language = str(self.ctx.config.get("language"))
        language = language if language in ("pt", "en") else i18n.detect()
        voice_key = "voice.portuguese" if language == "pt" else "voice.english"
        return {
            "analysis": data,
            "voice": analysis.voice_name(str(self.ctx.config.get(voice_key) or "")),
            "first_run": not self.ctx.paths.apps_file.exists(),
        }

    # ----------------------------------------------------------------- doctor

    async def doctor_check(self) -> list[DoctorCheck]:
        assert self.ctx is not None
        checks = await asyncio.to_thread(doctor.run_checks, self.ctx.paths, self.probe)
        self._fix_keys = {c.result.name: c.key for c in checks}
        return [c.result for c in checks]

    async def fix(self, check: str) -> DoctorCheck:
        key = self._fix_keys.get(check)
        if key is None:
            await self.doctor_check()
            key = self._fix_keys.get(check, "")
        return await asyncio.to_thread(doctor.fix, key, check, self.probe)

    async def on_report(self, req: Request, reply: Reply) -> dict[str, Any]:
        assert self.ctx is not None
        subsystems: dict[str, dict[str, Any]] = {}
        checks: list[dict[str, Any]] = []
        for name, rec in self.ctx.subsystems.items():
            subsystems[name] = {"state": rec.state.value, "error": rec.error}
            if rec.instance is None or rec.state != SubsystemState.RUNNING:
                continue
            try:
                found = await asyncio.wait_for(rec.instance.doctor_check(), CHECKS_TIMEOUT)
            except Exception as exc:
                found = [DoctorCheck(name, False, f"check failed: {type(exc).__name__}")]
            checks += [{"subsystem": name, "name": c.name, "ok": c.ok, "detail": c.detail} for c in found]
        facts = load_cached(self.ctx.paths.state_dir) or await self.analyze()
        text = doctor.report_text(
            version=jarvis_version(),
            facts=facts,
            subsystems=subsystems,
            checks=checks,
            log_lines=doctor.log_problems(self.ctx.paths.log_dir),
            scrub=doctor.Scrubber(),
            names=doctor.mcp_file_names(self.ctx.paths.mcp_file),
        )
        path = doctor.write_report(self.ctx.paths.state_dir, text)
        return {"path": str(path)}


def create() -> Subsystem:
    return SetupSubsystem()
