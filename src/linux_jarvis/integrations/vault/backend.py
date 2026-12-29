"""The vault backend (slot ``vault``): login from rbw (S1) and copy, generate, save (S2).

Plan 1007-1036, 2465-2480. The login flow, as ``tools/act.py`` runs it:

1. Claude calls ``act`` with ``{"login": true}``; it never knows which password.
2. The harness reads the tab address and calls ``find_login(url)``: an item whose URI
   host equals the tab host exactly. Anything else is refused (None).
3. Policy shows the site and the item name and waits for the yes.
4. ``credentials(candidate)`` reads the password into a bytearray; the desktop backend
   types it into the fields; act wipes it and tells Claude only "login filled".

S2, as the ``act`` step ``{"password": "copy" | "generate" | "save"}`` runs it (wired in
``tools/act.py``, docs/dev/requests/integrations-browser-vault.md A4): ``copy`` finds the
item like a login and calls ``copy_password``; ``generate`` calls
``generate_password(save=site_target(url))`` and desktop fills the new password in;
``save`` calls ``save_clipboard_password(site_target(url))``. Claude gets only the text
these return: never a password.

Every secret read here is taught to the secret filter (its keyed digest only), so it
is removed from any text that would leave afterwards. ``learn_vault`` teaches it every
login password of the vault while the vault is unlocked (plan 2593-2596: the filter
knows the vault's passwords).
"""

from __future__ import annotations

import encodings.idna
import logging
import re
from dataclasses import dataclass
from urllib.parse import urlsplit

from linux_jarvis import errors
from linux_jarvis.i18n import t
from linux_jarvis.integrations.vault import strings as _strings  # noqa: F401 - registers the catalog
from linux_jarvis.integrations.vault.api import Credentials, LoginCandidate
from linux_jarvis.integrations.vault.clipboard import Clipboard
from linux_jarvis.integrations.vault.filter import VaultSecretFilter
from linux_jarvis.integrations.vault.rbw import Entry, Rbw, wipe

log = logging.getLogger(__name__)

#: Length of generated passwords (the plan's login test used 32 characters, plan 3470).
GENERATED_LENGTH = 32
MIN_GENERATED, MAX_GENERATED = 12, 128
_OPAQUE = re.compile(r"^[a-z][a-z0-9+.\-]*:(?!\d)", re.I)  # a scheme, not "host:port"


def normalized_host(url: str | None) -> str | None:
    """Lowercase host of an address, without a trailing dot, in ASCII (punycode) form."""
    if not url:
        return None
    url = url.strip()
    if "://" not in url and _OPAQUE.match(url):
        return None  # about:blank, data:, javascript:, mailto: have no host
    try:
        parts = urlsplit(url if "//" in url else f"//{url}")
        host = parts.hostname
    except ValueError:
        return None
    if not host:
        return None
    host = host.rstrip(".").lower()
    if not host or any(c.isspace() for c in host):
        return None
    try:
        return ".".join(encodings.idna.ToASCII(label).decode("ascii") if label else "" for label in host.split("."))
    except UnicodeError:
        return None


def _scheme(url: str) -> str:
    url = url.strip()
    return url.split("://", 1)[0].lower() if "://" in url else ""


def match_entry(tab_url: str, entries: list[Entry]) -> tuple[Entry, str] | None:
    """The first login item (by name) with a URI whose host equals the tab host exactly.

    No subdomain, parent domain or look-alike match: ``accounts.google.com`` does not
    match ``google.com``. An ``http://`` tab never gets an item saved for ``https://``.
    The tab address must carry its scheme (the browser backend gives the document's own
    URL); without it (Chrome's bar hides it) http and https cannot be told apart: refused.
    """
    host = normalized_host(tab_url)
    if host is None:
        return None
    tab_scheme = _scheme(tab_url)
    if tab_scheme not in ("http", "https"):
        return None
    # shortcut: several items for one site -> the first by name is offered (the question
    # shows its name, so the user can say no); evolve: ask which one with Question.options.
    for entry in sorted(entries, key=lambda e: (e.name.lower(), e.id)):
        if entry.type.lower() != "login":
            continue
        for uri in entry.uris:
            if normalized_host(uri) != host:
                continue
            if tab_scheme == "http" and _scheme(uri) == "https":
                continue
            return entry, host
    return None


@dataclass(frozen=True)
class SaveTarget:
    """Where a generated or given password is saved."""

    name: str  # item name ("GitHub - work")
    user: str = ""
    url: str = ""  # tab address; its host becomes the item URI


def site_target(tab_url: str | None, user: str = "") -> SaveTarget | None:
    """Where a password generated or saved for this tab goes: a new item named after the
    tab's host, with that host as its URI. None when the tab is not an http(s) page."""
    host = normalized_host(tab_url)
    if host is None or _scheme(tab_url or "") not in ("http", "https"):
        return None
    return SaveTarget(name=host, user=user, url=tab_url or "")


class RbwVault:
    """``VaultBackend`` over rbw, plus the S2 actions (copy, generate, save)."""

    def __init__(self, rbw: Rbw, secrets: VaultSecretFilter, clipboard: Clipboard | None = None) -> None:
        self.rbw = rbw
        self.secrets = secrets
        self.clipboard = clipboard or Clipboard()
        self._users: dict[str, str] = {}
        self.uses = 0  # successful secret reads this session (status line)

    # ---------------------------------------------------------------- S1

    async def find_login(self, url: str) -> LoginCandidate | None:
        if normalized_host(url) is None:
            return None
        found = match_entry(url, await self.rbw.entries())
        if found is None:
            log.info("no vault item for this exact site")
            return None
        entry, host = found
        self._users[entry.id] = entry.user
        return LoginCandidate(site=host, item_name=entry.name or host, item_id=entry.id)

    async def credentials(self, candidate: LoginCandidate) -> Credentials:
        user = self._users.get(candidate.item_id)
        if user is None:  # candidate not made by find_login in this session
            entry = next((e for e in await self.rbw.entries() if e.id == candidate.item_id), None)
            if entry is None or match_entry(f"https://{candidate.site}/", [entry]) is None:
                raise errors.JarvisError(t("vault.item_gone.what"), t("vault.item_gone.fix"), code="vault_item_gone")
            user = entry.user
        password = await self.rbw.password(candidate.item_id)
        self.secrets.learn(password)
        self.uses += 1
        return Credentials(user, password)

    # ---------------------------------------------------------------- S2

    async def copy_password(self, candidate: LoginCandidate) -> str:
        """Copy the item's password to the clipboard (cleared after 30 s). Returns the
        only text Claude gets (English, like every tool result): no password."""
        creds = await self.credentials(candidate)
        try:
            await self.clipboard.copy_secret(creds.password)
        finally:
            creds.wipe()
        return f"password copied; the clipboard clears in {self.clipboard.clear_after:g} s"

    async def generate_password(self, *, length: int = GENERATED_LENGTH, save: SaveTarget | None = None) -> Credentials:
        """A new random password, saved as a new item when ``save`` is given. The caller
        fills it (desktop) or copies it, then wipes it."""
        if not MIN_GENERATED <= length <= MAX_GENERATED:
            raise errors.JarvisError(
                t("vault.bad_length.what", min=MIN_GENERATED, max=MAX_GENERATED),
                t("vault.bad_length.fix"),
                code="vault_bad_length",
            )
        uri = _item_uri(save.url) if save else ""
        password = await self.rbw.generate(
            length, name=save.name if save else "", user=save.user if save else "", uri=uri
        )
        self.secrets.learn(password)
        self.uses += 1
        return Credentials(save.user if save else "", password)

    async def save_password(self, target: SaveTarget, password: bytearray) -> str:
        """Save a password the user gave (e.g. from the clipboard) as a new item. Wipes it."""
        try:
            self.secrets.learn(password)
            await self.rbw.add(target.name, password, user=target.user, uri=_item_uri(target.url))
        finally:
            wipe(password)
        return f"password saved in the vault as {target.name!r}"

    async def save_clipboard_password(self, target: SaveTarget) -> str:
        """Save the password the user copied as a new item (S2 "save"). It goes from the
        clipboard into a bytearray and to rbw's stdin, then is wiped."""
        return await self.save_password(target, await self.clipboard.read_secret())

    async def learn_vault(self) -> bool:
        """Teach the secret filter every login password of the vault; each one is wiped
        right after its digest is taken. Never opens rbw's unlock window: it stops when the
        vault is (or becomes) locked. True when every login item was read."""
        if not await self.rbw.unlocked():
            return False
        learned = 0
        for entry in await self.rbw.entries():
            if entry.type.lower() != "login":
                continue
            # "rbw get" on a locked vault would ask for the master password by itself
            if not await self.rbw.unlocked():
                return False
            try:
                password = await self.rbw.password(entry.id)
            except errors.JarvisError as exc:
                if exc.code == "vault_locked":
                    return False
                continue  # an item without a password, or gone meanwhile
            try:
                self.secrets.learn(password)
            finally:
                wipe(password)
            learned += 1
        log.info("secret filter knows %d vault passwords", learned)
        return True

    async def unlocked(self) -> bool:
        return await self.rbw.unlocked()


def _item_uri(url: str) -> str:
    """``https://<host>/``; ``http://`` only for an http tab (login there refuses https items)."""
    host = normalized_host(url)
    return f"{'http' if _scheme(url) == 'http' else 'https'}://{host}/" if host else ""
