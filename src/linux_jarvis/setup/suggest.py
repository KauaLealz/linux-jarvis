"""Suggest a permission for each app (P2; plan 287-322).

The suggestion comes from the category the app declares to Ubuntu (its .desktop file)
and from a list of known names. When the two disagree, the stricter one wins; when
nothing matches, the suggestion is "only when I ask" (``on_request``).

    blocked      banks, finance and password managers
    on_request   chat, e-mail and contacts (and anything we are not sure about)
    allowed      browser, editor, terminal, files, LibreOffice and common tools

Pure functions, no I/O. Owner: setup (K05).
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from linux_jarvis.policy.types import AppPermission

_ORDER = (AppPermission.ALLOWED, AppPermission.ON_REQUEST, AppPermission.BLOCKED)

#: Freedesktop categories (main and additional) -> suggestion.
BLOCKED_CATEGORIES = frozenset({"Finance", "Security"})
ON_REQUEST_CATEGORIES = frozenset(
    {
        "Chat",
        "InstantMessaging",
        "IRCClient",
        "Email",
        "ContactManagement",
        "VideoConference",
        "Telephony",
        "Calendar",
        "Feed",
        "News",
    }
)
ALLOWED_CATEGORIES = frozenset(
    {
        "WebBrowser",
        "TextEditor",
        "IDE",
        "Development",
        "TerminalEmulator",
        "FileManager",
        "Office",
        "WordProcessor",
        "Spreadsheet",
        "Presentation",
        "Viewer",
        "Graphics",
        "AudioVideo",
        "Audio",
        "Video",
        "Player",
        "Music",
        "Utility",
        "Calculator",
        "Clock",
        "Documentation",
        "Education",
        "Science",
        "Game",
        "Settings",
        "System",
        "Monitor",
        "PackageManager",
        "Archiving",
        "Compression",
        "Photography",
        "2DGraphics",
        "3DGraphics",
        "RasterGraphics",
        "VectorGraphics",
        "Accessibility",
        "Maps",
    }
)

#: Known names (lower case, matched as whole words in the id or the name) for apps that
#: declare a vague category, e.g. Bitwarden ("Utility"), 1Password ("Office"), Zoom ("Network").
KNOWN_BLOCKED = (
    # password managers and keyrings
    "bitwarden",
    "vaultwarden",
    "keepass",
    "keepassxc",
    "keepassx",
    "1password",
    "enpass",
    "lastpass",
    "dashlane",
    "protonpass",
    "proton pass",
    "nordpass",
    "seahorse",
    "kwalletmanager",
    "secrets",
    "authenticator",
    # finance and banks
    "gnucash",
    "homebank",
    "kmymoney",
    "skrooge",
    "moneydance",
    "money manager",
    "electrum",
    "exodus",
    "ledger live",
    "ledgerlive",
    "trezor",
    "wasabi",
    "sparrow",
    "monero",
    "binance",
    "coinbase",
    "nubank",
    "itau",
    "itaú",
    "bradesco",
    "santander",
    "banco",
    "bank",
    "paypal",
    "mercado pago",
    "picpay",
)
KNOWN_ON_REQUEST = (
    "whatsapp",
    "telegram",
    "signal",
    "slack",
    "discord",
    "element",
    "teams",
    "zoom",
    "skype",
    "zapzap",
    "ferdium",
    "franz",
    "rambox",
    "thunderbird",
    "evolution",
    "geary",
    "mailspring",
    "betterbird",
    "contacts",
    "messenger",
    "wire",
    "viber",
    "mattermost",
    "rocket.chat",
    "zulip",
    "fractal",
    "polari",
    "hexchat",
    "pidgin",
    "jitsi",
    "webex",
)


def _words(text: str) -> str:
    """'org.telegram.desktop' -> ' org telegram desktop ' (for whole-word matching)."""
    return " " + re.sub(r"[^0-9a-zà-ÿ]+", " ", text.lower()) + " "


def _known(names: Iterable[str], haystack: str) -> bool:
    return any(_words(n) in haystack for n in names)


def stricter(a: AppPermission, b: AppPermission) -> AppPermission:
    return a if _ORDER.index(a) >= _ORDER.index(b) else b


def from_categories(categories: Iterable[str]) -> AppPermission | None:
    cats = {c.strip() for c in categories if c and c.strip()}
    if cats & BLOCKED_CATEGORIES:
        return AppPermission.BLOCKED
    if cats & ON_REQUEST_CATEGORIES:
        return AppPermission.ON_REQUEST
    if cats & ALLOWED_CATEGORIES:
        return AppPermission.ALLOWED
    return None


def from_name(app_id: str, name: str) -> AppPermission | None:
    hay = _words(f"{app_id} {name}")
    if _known(KNOWN_BLOCKED, hay):
        return AppPermission.BLOCKED
    if _known(KNOWN_ON_REQUEST, hay):
        return AppPermission.ON_REQUEST
    return None


def suggest(app_id: str, name: str, categories: Iterable[str]) -> tuple[AppPermission, str]:
    """(suggestion, why) where why is "category", "name" or "doubt"."""
    by_cat = from_categories(categories)
    by_name = from_name(app_id, name)
    if by_cat is None and by_name is None:
        return AppPermission.ON_REQUEST, "doubt"
    if by_name is None:
        return by_cat or AppPermission.ON_REQUEST, "category"
    if by_cat is None or stricter(by_name, by_cat) != by_cat:
        return by_name, "name"
    return by_cat, "category"
