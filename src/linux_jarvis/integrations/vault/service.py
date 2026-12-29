"""Subsystem ``integrations.vault``: registers the secret filter (slot ``secrets``) and the
rbw vault (slot ``vault``). K14, K27; plan 1007-1036, 2465-2480.

Never an MCP for passwords: the vault is part of the harness (plan 2465-2468).
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING

from linux_jarvis.i18n import t
from linux_jarvis.integrations.vault import strings as _strings  # noqa: F401 - registers the catalog
from linux_jarvis.integrations.vault.backend import RbwVault
from linux_jarvis.integrations.vault.clipboard import Clipboard
from linux_jarvis.integrations.vault.filter import VaultSecretFilter
from linux_jarvis.integrations.vault.rbw import LOCK_TIMEOUT_SECONDS, Rbw
from linux_jarvis.subsystem import DoctorCheck, Level, Subsystem, SubsystemStatus

if TYPE_CHECKING:
    from linux_jarvis.subsystem import DaemonContext

log = logging.getLogger(__name__)

CHECK_RBW = "vault.rbw"
CHECK_LOCK = "vault.lock_timeout"
CHECK_CLIPBOARD = "vault.clipboard"
#: The status row asks rbw again (``rbw unlocked``: no unlock window, no timer reset)
#: when its lock state is older than this.
REFRESH_AFTER = 60.0


class VaultService(Subsystem):
    name = "integrations.vault"

    def __init__(self, rbw: Rbw | None = None, clipboard: Clipboard | None = None) -> None:
        self.secrets = VaultSecretFilter()
        self.rbw = rbw or Rbw()
        self.vault = RbwVault(self.rbw, self.secrets, clipboard or Clipboard())
        self._refresh: asyncio.Task[bool] | None = None
        # The whole vault is taught to the secret filter once per run, the first time
        # the vault is seen unlocked (at start, or after the user unlocks it later).
        # shortcut: items added outside Jarvis after that are known only once used here;
        # evolve: reload when ``rbw list`` changes.
        self._learn: asyncio.Task[None] | None = None
        self._learned = False
        self.rbw.on_unlocked = self._learn_vault_soon

    async def start(self, ctx: DaemonContext) -> None:
        # The filter first: without it, memory and core fail closed (NotBuiltSecretFilter).
        ctx.backends.register("secrets", self.secrets)
        ctx.backends.register("vault", self.vault)
        if self.rbw.path() is not None:
            await self.rbw.unlocked()

    def _learn_vault_soon(self) -> None:
        if self._learned or (self._learn is not None and not self._learn.done()):
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._learn = loop.create_task(self._learn_vault())

    async def _learn_vault(self) -> None:
        try:
            self._learned = await self.vault.learn_vault()
        except Exception as exc:  # tried again the next time the vault is seen unlocked
            log.info("could not read the vault for the secret filter: %s", getattr(exc, "code", type(exc).__name__))

    def _refresh_if_stale(self) -> None:
        if self._refresh is not None and not self._refresh.done():
            return
        if self.rbw.last_unlocked is not None and time.monotonic() - self.rbw.state_at < REFRESH_AFTER:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return  # no loop (a test calling status() directly): keep the known state
        self._refresh = loop.create_task(self.rbw.unlocked())

    async def stop(self) -> None:
        for task in (self._refresh, self._learn):
            if task is not None:
                task.cancel()
        await self.vault.clipboard.aclose()  # a copied password never outlives the daemon
        self.secrets.known.clear()

    def status(self) -> SubsystemStatus:
        if self.rbw.path() is None:
            return SubsystemStatus(Level.OFF, t("vault.status.missing"))
        self._refresh_if_stale()
        state = self.rbw.known_state()
        if state is None:
            return SubsystemStatus(Level.OK, t("vault.status.unknown"))
        return SubsystemStatus(Level.OK, t("vault.status.unlocked" if state else "vault.status.locked"))

    async def doctor_check(self) -> list[DoctorCheck]:
        name = t("vault.doctor.rbw")
        if self.rbw.path() is None:
            return [DoctorCheck(name, False, t("vault.missing.what"), t("vault.missing.fix"))]
        checks: list[DoctorCheck] = []
        try:
            version = await self.rbw.version()
            state = t("vault.status.unlocked") if await self.rbw.unlocked() else t("vault.status.locked")
            checks.append(DoctorCheck(name, True, f"{version}, {state}"))
        except Exception as exc:  # doctor never raises
            checks.append(DoctorCheck(name, False, getattr(exc, "what", str(exc)), getattr(exc, "fix", "")))
            return checks
        try:
            seconds = int(str((await self.rbw.config()).get("lock_timeout", LOCK_TIMEOUT_SECONDS)))
        except Exception:
            seconds = -1
        ok = seconds == LOCK_TIMEOUT_SECONDS
        checks.append(
            DoctorCheck(
                t("vault.doctor.lock"),
                ok,
                "" if ok else t("vault.doctor.lock.bad", seconds=seconds),
                "" if ok else t("vault.doctor.lock.fix"),
                fixable=not ok and seconds > 0,
            )
        )
        cmds = self.vault.clipboard.commands()
        checks.append(
            DoctorCheck(
                t("vault.doctor.clipboard"),
                cmds is not None,
                cmds[0][0] if cmds else t("vault.no_clipboard.what"),
                "" if cmds else t("vault.no_clipboard.fix"),
            )
        )
        return checks

    async def fix(self, check: str) -> DoctorCheck:
        if check in (CHECK_LOCK, t("vault.doctor.lock")):
            try:
                await self.rbw.set_lock_timeout(LOCK_TIMEOUT_SECONDS)
            except Exception as exc:
                return DoctorCheck(t("vault.doctor.lock"), False, getattr(exc, "what", str(exc)))
            return DoctorCheck(t("vault.doctor.lock"), True)
        return await super().fix(check)


def create() -> Subsystem:
    return VaultService()
