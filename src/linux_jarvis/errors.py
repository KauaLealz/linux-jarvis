"""User-facing errors (I8): every error says what happened and how to fix it.

Raise ``JarvisError(what, fix)`` anywhere a person will read the message. The CLI
prints both lines, the socket carries both fields, tools turn it into
``ok: false`` text. Never raise a bare exception at the user.

Stdlib only (used by the ``stop``/``mute`` fast path). Owner: foundation (K02).
"""

from __future__ import annotations

from typing import Any

from linux_jarvis.i18n import t


class JarvisError(Exception):
    """An error with a fix. ``code`` is a stable machine-readable id (for --json and tests)."""

    def __init__(self, what: str, fix: str, *, code: str = "error") -> None:
        super().__init__(what)
        self.what = what
        self.fix = fix
        self.code = code

    def to_wire(self) -> dict[str, str]:
        return {"code": self.code, "what": self.what, "fix": self.fix}

    @classmethod
    def from_wire(cls, data: Any) -> JarvisError:
        if not isinstance(data, dict):
            return protocol_error()
        return cls(str(data.get("what", "")), str(data.get("fix", "")), code=str(data.get("code", "error")))

    def render(self) -> str:
        return f"{t('error.what', what=self.what)}\n{t('error.fix', fix=self.fix)}"

    def __str__(self) -> str:
        return self.render()


def _make(code: str, **params: object) -> JarvisError:
    return JarvisError(t(f"error.{code}.what", **params), t(f"error.{code}.fix", **params), code=code)


def daemon_not_running() -> JarvisError:
    return _make("daemon_not_running")


def daemon_busy(seconds: float) -> JarvisError:
    return _make("daemon_busy", seconds=f"{seconds:g}")


def protocol_error() -> JarvisError:
    return _make("protocol")


def not_built(feature: str) -> JarvisError:
    """A command or tool whose module is not implemented yet. ``feature`` is an i18n key
    ("feature.shell") or plain text."""
    return _make("not_built", feature=t(feature) if feature.startswith("feature.") else feature)


def unknown_command(cmd: str) -> JarvisError:
    return _make("unknown_command", cmd=cmd)


def config_invalid(detail: str, path: object) -> JarvisError:
    return _make("config_invalid", detail=detail, path=path)


def from_jarvis() -> JarvisError:
    """A permission-loosening request that came from Jarvis's own cgroup (plan 1906-1909)."""
    return _make("from_jarvis")


def already_running() -> JarvisError:
    return _make("already_running")


def internal(detail: str) -> JarvisError:
    return _make("internal", detail=detail)


def start_failed(seconds: float, log: object) -> JarvisError:
    return _make("start_failed", seconds=f"{seconds:g}", log=log)


def bad_argument(detail: str, cmd: str) -> JarvisError:
    return _make("bad_argument", detail=detail, cmd=cmd)


def newer_database(current: int, latest: int) -> JarvisError:
    """jarvis.db has a schema version this build does not know (a rollback by hand)."""
    return _make("newer_database", current=current, latest=latest)
