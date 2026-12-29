"""Contract of the vault (rbw login, K14/K27) and the secret filter (K14).

The password never reaches Claude (plan 2465-2478): ``act`` with ``{"login": true}``
asks the vault for an item whose domain matches the tab exactly, policy shows the
site and item name, and the desktop backend types the credentials directly.

Registered with ``ctx.backends.register("vault", impl)`` and
``ctx.backends.register("secrets", filter_impl)``. Owner: integrations-browser-vault.

``image_must_be_refused(elements)`` is a pure check (no vault needed): no image is sent
while a password field shows (S3, plan 1029-1031, 2594). Desktop passes the elements it
walked, as objects with ``role``, ``showing`` and ``attributes`` (``ElementInfo``).

Owner of this file: foundation (K02). Shared contract.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from linux_jarvis import errors
from linux_jarvis.integrations.vault.filter import ElementInfo, image_must_be_refused

__all__ = [
    "Credentials",
    "ElementInfo",
    "LoginCandidate",
    "NotBuiltSecretFilter",
    "NotBuiltVault",
    "SecretFilter",
    "VaultBackend",
    "image_must_be_refused",
]


@dataclass(frozen=True)
class LoginCandidate:
    site: str  # exact host of the tab
    item_name: str  # shown in the question ("Gmail - work")
    item_id: str


class Credentials:
    """Username and password for one login step. Call ``wipe()`` right after typing."""

    __slots__ = ("password", "username")

    def __init__(self, username: str, password: bytearray) -> None:
        self.username = username
        self.password = password

    def wipe(self) -> None:
        for i in range(len(self.password)):
            self.password[i] = 0
        self.password = bytearray()

    def __repr__(self) -> str:  # never print the secret
        return f"Credentials(username={self.username!r}, password=<{len(self.password)} bytes>)"


@runtime_checkable
class VaultBackend(Protocol):
    async def find_login(self, url: str) -> LoginCandidate | None:
        """Item whose URI host equals the tab's host exactly; None otherwise."""
        ...

    async def credentials(self, candidate: LoginCandidate) -> Credentials: ...


@runtime_checkable
class SecretFilter(Protocol):
    def redact(self, text: str) -> str:
        """Remove vault passwords, codes, card and ID numbers before text is shown,
        stored or sent to Claude."""
        ...


class NotBuiltVault:
    async def find_login(self, url: str) -> LoginCandidate | None:
        raise errors.not_built("feature.vault")

    async def credentials(self, candidate: LoginCandidate) -> Credentials:
        raise errors.not_built("feature.vault")


class NotBuiltSecretFilter:
    """Fails closed: nothing is stored or shown unfiltered."""

    def redact(self, text: str) -> str:
        raise errors.not_built("feature.secrets")
