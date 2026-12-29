"""What apps.toml says about an app, and storing the answer to the new-app question (P4).

apps.toml belongs to policy (plan 1868-1884: "only the harness writes it"). Reads go
through ``PolicyQueries.app_permission`` and the answer to the new-app question through
``PolicyControls.change_app(app, perm, clicked=True)`` (the notification is the click).
Without the real engine (policy not running: the stub is neither) this module reads the
file and writes the one ``[apps]`` key itself, keeping the file's comments.
"""

from __future__ import annotations

import logging
import os
import tempfile
import tomllib
from collections.abc import Callable
from pathlib import Path
from typing import Any

import tomlkit

from linux_jarvis.policy.types import AppPermission, PolicyControls, PolicyQueries

log = logging.getLogger(__name__)


class AppStore:
    def __init__(self, path: Path, policy: Callable[[], Any] = lambda: None) -> None:
        self.path = path
        self._policy = policy
        self._mtime: float | None = None
        self._apps: dict[str, str] = {}

    def _load(self) -> dict[str, str]:
        try:
            mtime = self.path.stat().st_mtime
        except FileNotFoundError:
            self._mtime, self._apps = None, {}
            return self._apps
        if mtime != self._mtime:
            try:
                data = tomllib.loads(self.path.read_text(encoding="utf-8"))
                apps = data.get("apps", {})
                self._apps = {str(k): str(v) for k, v in apps.items()} if isinstance(apps, dict) else {}
            except (OSError, tomllib.TOMLDecodeError) as exc:
                log.warning("apps.toml unreadable: %s", exc)
                self._apps = {}
            self._mtime = mtime
        return self._apps

    def permission(self, app: str) -> AppPermission | None:
        policy = self._policy()
        if isinstance(policy, PolicyQueries):
            return policy.app_permission(app)
        raw = self._load().get(app)
        try:
            return AppPermission(raw) if raw is not None else None
        except ValueError:
            return AppPermission.BLOCKED  # unknown value: the stricter one

    async def set(self, app: str, permission: AppPermission) -> None:
        """Store the user's answer (given by a click on the notification)."""
        policy = self._policy()
        if isinstance(policy, PolicyControls):
            await policy.change_app(app, permission, clicked=True)
            return
        # Policy is not running (the stub): nobody else writes the file meanwhile.
        self._write(app, permission)

    def _write(self, app: str, permission: AppPermission) -> None:
        doc = tomlkit.parse(self.path.read_text(encoding="utf-8")) if self.path.exists() else tomlkit.document()
        apps = doc.get("apps")
        if apps is None:
            apps = tomlkit.table()
            doc["apps"] = apps
        apps[app] = permission.value  # type: ignore[index]
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".apps-", suffix=".toml")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(tomlkit.dumps(doc))
        os.replace(tmp, self.path)
        self._mtime = None
