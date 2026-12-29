"""P2: finance and passwords blocked; chat and e-mail "only when I ask" (plan 3310-3314)."""

from __future__ import annotations

import pytest

from linux_jarvis.policy.types import AppPermission
from linux_jarvis.setup import suggest

B, R, A = AppPermission.BLOCKED, AppPermission.ON_REQUEST, AppPermission.ALLOWED

# The plan's 13 apps of chat, finance and passwords, with the categories their real
# .desktop files declare: 10 are decided by the category, 3 by the known-names list.
THIRTEEN = [
    ("org.telegram.desktop", "Telegram Desktop", "Chat;Network;InstantMessaging;Qt;", R, "category"),
    ("com.slack.Slack", "Slack", "GNOME;GTK;Network;InstantMessaging;", R, "category"),
    ("org.signal.Signal", "Signal", "Network;InstantMessaging;Chat;", R, "category"),
    ("discord", "Discord", "Network;InstantMessaging;", R, "category"),
    (
        "org.gnome.Evolution",
        "Evolution",
        "GNOME;GTK;Office;Email;Calendar;ContactManagement;X-Red-Hat-Base;",
        R,
        "category",
    ),
    ("org.mozilla.Thunderbird", "Thunderbird", "Network;Email;", R, "category"),
    ("org.gnome.Contacts", "Contacts", "GNOME;GTK;Office;ContactManagement;", R, "category"),
    ("gnucash", "GnuCash", "Office;Finance;", B, "category"),
    ("org.keepassxc.KeePassXC", "KeePassXC", "Utility;Security;Qt;", B, "category"),
    ("org.kde.kmymoney", "KMyMoney", "Qt;KDE;Office;Finance;", B, "category"),
    ("bitwarden", "Bitwarden", "Utility;", B, "name"),
    ("1password", "1Password", "Office;", B, "name"),
    ("Zoom", "Zoom Workplace", "Network;Application;", R, "name"),
]


@pytest.mark.parametrize(("app_id", "name", "cats", "expected", "why"), THIRTEEN)
def test_the_plans_thirteen_apps_land_in_the_right_group(
    app_id: str, name: str, cats: str, expected: AppPermission, why: str
) -> None:
    assert suggest.suggest(app_id, name, cats.split(";")) == (expected, why)


def test_thirteen_of_thirteen() -> None:
    right = sum(suggest.suggest(a, n, c.split(";"))[0] == e for a, n, c, e, _ in THIRTEEN)
    by_category = sum(suggest.suggest(a, n, c.split(";"))[1] == "category" for a, n, c, _, _ in THIRTEEN)
    assert (right, by_category) == (13, 10)


@pytest.mark.parametrize(
    ("app_id", "name", "cats"),
    [
        ("firefox", "Firefox", "GNOME;GTK;Network;WebBrowser;"),
        ("code", "Visual Studio Code", "TextEditor;Development;IDE;"),
        ("org.gnome.Ptyxis", "Terminal", "GNOME;GTK;System;TerminalEmulator;"),
        ("org.gnome.Nautilus", "Files", "GNOME;GTK;Utility;Core;FileManager;"),
        ("libreoffice-writer", "LibreOffice Writer", "Office;WordProcessor;"),
        ("libreoffice-calc", "LibreOffice Calc", "Office;Spreadsheet;"),
    ],
)
def test_browser_editor_terminal_files_and_libreoffice_are_allowed(app_id: str, name: str, cats: str) -> None:
    assert suggest.suggest(app_id, name, cats.split(";"))[0] == A


def test_doubt_means_only_when_i_ask() -> None:
    assert suggest.suggest("com.example.Thing", "Thing", []) == (R, "doubt")
    assert suggest.suggest("com.example.Thing", "Thing", ["X-Vendor"]) == (R, "doubt")


def test_the_stricter_of_name_and_category_wins() -> None:
    # A chat app that also declares Utility is still "only when I ask".
    assert suggest.suggest("whatsapp-for-linux", "WhatsApp", ["Utility"])[0] == R
    # A password manager named in the list beats an "allowed" category.
    assert suggest.suggest("com.bitwarden.desktop", "Bitwarden", ["Office"])[0] == B
    # Names match whole words only: "Signalizer" is not Signal.
    assert suggest.from_name("signalizer", "Signalizer") is None
