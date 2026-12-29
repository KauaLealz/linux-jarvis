from __future__ import annotations

import ast
import datetime as dt
import subprocess
import sys
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

from linux_jarvis import i18n
from linux_jarvis.desktop.api import WindowInfo
from linux_jarvis.integrations.browser import links
from linux_jarvis.integrations.browser.address import (
    find_address,
    host_of,
    is_browser,
    is_chromium,
    is_private_window,
    looks_like_address,
)
from linux_jarvis.integrations.browser.api import BrowserBackend
from linux_jarvis.integrations.browser.backend import AtspiBrowser
from linux_jarvis.integrations.browser.sites import lookup_site, site_keys

# ---------------------------------------------------------------- fake accessible tree


@dataclass
class N:
    role_: str
    name_: str = ""
    text_: str = ""
    attrs: dict[str, str] = field(default_factory=dict)
    kids: list[N] = field(default_factory=list)
    show: bool = True
    focus: bool = False
    url: str = ""  # document URL (DocURL / URI), set by the browser

    def document_url(self) -> str:
        return self.url

    def role(self) -> str:
        return self.role_

    def name(self) -> str:
        return self.name_

    def attributes(self) -> Mapping[str, str]:
        return self.attrs

    def showing(self) -> bool:
        return self.show

    def focused(self) -> bool:
        return self.focus

    def text(self) -> str:
        return self.text_

    def children(self) -> Iterable[N]:
        return self.kids


def _https(url: str) -> str:
    return url if "://" in url else f"https://{url}"


def firefox(url: str, *, focus: bool = False, page: list[N] | None = None, doc_url: str | None = None) -> N:
    bar = N("entry", "Search or enter address", url, {"id": "urlbar-input", "tag": "input"}, focus=focus)
    toolbar = N("tool bar", "Navigation", kids=[N("push button", "Back"), N("combo box", kids=[bar])])
    doc = N("document web", "Inbox", kids=page or [], url=_https(url) if doc_url is None else doc_url)
    hidden_tab = N("document web", "Other tab", url="https://other.example/", show=False)
    tabs = [N("internal frame", kids=[hidden_tab], show=False), N("internal frame", kids=[doc])]
    return N("frame", "Inbox - Gmail — Mozilla Firefox", kids=[toolbar, N("panel", kids=tabs)])


def chrome(url: str, name: str = "Address and search bar", doc_url: str | None = None) -> N:
    # attributes as Chrome 14x exposes them (seen in headless GNOME)
    omnibox = N("entry", name, url, {"id": "view_1012", "class": "OmniboxViewViews", "keyshortcuts": "Ctrl+L"})
    toolbar = N("tool bar", kids=[N("push button", "Reload"), omnibox])
    fake_bar = N("entry", "Address and search bar", "https://evil.io/fake")
    doc = N("document web", kids=[fake_bar], url=_https(url) if doc_url is None else doc_url)
    return N("frame", "Inbox - Google Chrome", kids=[N("panel", kids=[doc]), toolbar])


def test_firefox_address_is_the_document_url() -> None:
    assert find_address(firefox("mail.google.com/mail/u/0/#inbox")) == "https://mail.google.com/mail/u/0/#inbox"
    assert find_address(firefox("https://accounts.google.com/v3/signin")) == "https://accounts.google.com/v3/signin"
    http = firefox("127.0.0.1:8080/login", doc_url="http://127.0.0.1:8080/login")
    assert find_address(http) == "http://127.0.0.1:8080/login"


def test_chrome_omnibox_and_page_is_never_searched() -> None:
    assert find_address(chrome("mail.google.com/mail/u/0/")) == "https://mail.google.com/mail/u/0/"
    assert (
        find_address(chrome("calendar.google.com/", "Barra de endereço e de pesquisa"))
        == "https://calendar.google.com/"
    )


def test_chrome_hidden_scheme_and_www_come_from_the_document() -> None:
    # Chrome shows "example.com/login" for http://www.example.com/login
    frame = chrome("example.com/login", doc_url="http://www.example.com/login")
    assert find_address(frame) == "http://www.example.com/login"


def test_text_typed_in_the_bar_but_not_loaded_is_refused() -> None:
    # A page drove the bar to "accounts.google.com" and moved the focus back to the page.
    assert find_address(firefox("accounts.google.com", doc_url="https://evil.example/login")) is None
    assert find_address(chrome("accounts.google.com", doc_url="https://evil.example/login")) is None
    # "www." is only allowed one way: the bar may hide it, not add it.
    assert find_address(chrome("www.example.com", doc_url="https://example.com/")) is None


def test_no_readable_document_means_unknown() -> None:
    assert find_address(firefox("mail.google.com/", doc_url="")) is None
    assert find_address(firefox("about:preferences", doc_url="about:preferences")) is None


def test_an_iframe_url_is_never_taken() -> None:
    iframe = N("document web", "Google", url="https://accounts.google.com/")
    frame = firefox("accounts.google.com", doc_url="https://evil.example/", page=[N("internal frame", kids=[iframe])])
    assert find_address(frame) is None


def test_fake_bar_inside_the_page_is_ignored() -> None:
    page = [N("entry", "Search or enter address", "https://mail.google.com/", {"id": "urlbar-input"})]
    frame = firefox("", page=page, doc_url="https://mail.google.com/")
    assert find_address(frame) is None


def test_browser_names_are_whole_words() -> None:
    for app in ("firefox", "org.mozilla.firefox", "firefox_firefox", "Google Chrome", "google-chrome",
                "chromium-browser", "microsoft-edge", "Microsoft Edge", "com.brave.Browser",
                "app.zen_browser.zen", "org.gnome.Epiphany", "vivaldi-stable"):  # fmt: skip
        assert is_browser(app), app
    for app in ("Ledger Live", "zenity", "Knowledge Base", "Cooperative", "org.gnome.TextEditor", ""):
        assert not is_browser(app), app
    assert is_chromium("microsoft-edge") and not is_chromium("firefox") and not is_chromium("Ledger Live")


def test_host_of() -> None:
    assert host_of("https://Mail.Google.com./x") == "mail.google.com"
    assert host_of("127.0.0.1:8080/x") == "127.0.0.1"
    assert host_of("https://bücher.de/") == "xn--bcher-kva.de"
    assert host_of("about:blank") is None and host_of("data:text/html,x") is None and host_of("") is None


def test_focused_bar_is_not_trusted() -> None:
    assert find_address(firefox("bank.com", focus=True)) is None


def test_unknown_language_falls_back_to_an_address_entry() -> None:
    bar = N("tool bar", kids=[N("entry", "Suche", "zoeken"), N("entry", "Adresse", "github.com/x")])
    frame = N("frame", kids=[bar, N("document web", url="https://github.com/x")])
    assert find_address(frame) == "https://github.com/x"


def test_hidden_bar_and_non_address_text() -> None:
    hidden = N("frame", kids=[N("entry", "Address and search bar", "github.com", show=False)])
    assert find_address(hidden) is None
    assert find_address(chrome("how to cook rice")) is None
    assert looks_like_address("about:preferences") and not looks_like_address("two words")
    assert looks_like_address("127.0.0.1:45125/login.html") and looks_like_address("localhost:8080")


def test_private_windows() -> None:
    assert is_private_window("firefox", "Gmail — Mozilla Firefox Private Browsing")
    assert is_private_window("firefox_firefox", "Gmail — Navegação privativa do Mozilla Firefox")
    assert is_private_window("google-chrome", "Gmail", "Gmail - Google Chrome (Incognito)")
    assert is_private_window("google-chrome", "Gmail - Google Chrome (anônima)")
    assert is_private_window("google-chrome", "Test login - Google Chrome (Modo anônimo)")
    assert is_private_window("microsoft-edge", "Bing - [InPrivate] - Microsoft Edge")
    assert not is_private_window("firefox", "Inbox - Gmail — Mozilla Firefox")
    assert not is_private_window("org.gnome.TextEditor", "notes (Incognito)")


# ---------------------------------------------------------------- the backend with a fake Atspi


class FakeAccessible:
    def __init__(self, node: N, pid: int = 0) -> None:
        self.node, self.pid = node, pid

    def get_role_name(self) -> str:
        return self.node.role_

    def get_name(self) -> str:
        return self.node.name_

    def get_attributes(self) -> dict[str, str]:
        return self.node.attrs

    def get_process_id(self) -> int:
        return self.pid

    def get_child_count(self) -> int:
        return len(self.node.kids)

    def get_child_at_index(self, i: int) -> FakeAccessible:
        return FakeAccessible(self.node.kids[i], self.pid)

    def get_state_set(self) -> Any:
        node = self.node

        class States:
            def contains(self, st: str) -> bool:
                return {"SHOWING": node.show, "FOCUSED": node.focus, "ACTIVE": True}[st]

        return States()


class FakeAtspi:
    class StateType:
        SHOWING, FOCUSED, ACTIVE = "SHOWING", "FOCUSED", "ACTIVE"

    class Text:
        @staticmethod
        def get_text(e: FakeAccessible, start: int, end: int) -> str:
            return e.node.text_

    class Document:
        @staticmethod
        def get_document_attribute_value(e: FakeAccessible, key: str) -> str:
            if e.node.role_ not in ("document web", "document frame"):
                raise RuntimeError("no Document interface")
            return e.node.url if key == "DocURL" else ""  # Gecko's key; Chromium answers "URI"

    def __init__(self, apps: list[tuple[N, int]]) -> None:
        self._desk = N("desktop", kids=[a for a, _ in apps])
        self._pids = [p for _, p in apps]

    def get_desktop(self, i: int) -> Any:
        atspi = self

        class Desk:
            def get_child_count(self) -> int:
                return len(atspi._pids)

            def get_child_at_index(self, i: int) -> FakeAccessible:
                return FakeAccessible(atspi._desk.kids[i], atspi._pids[i])

        return Desk()


class InlineGlib:
    async def run(self, fn: Callable[..., Any], *args: Any, timeout: float = 0.8) -> Any:
        return fn(*args)


async def test_backend_reads_the_right_window() -> None:
    other = N("application", "Firefox", kids=[firefox("github.com/")])
    other.kids[0].name_ = "GitHub — Mozilla Firefox"
    mine = N("application", "Firefox", kids=[firefox("mail.google.com/mail/u/0/#inbox")])
    atspi = FakeAtspi([(other, 11), (mine, 10)])
    backend = AtspiBrowser(InlineGlib(), atspi)  # type: ignore[arg-type]
    assert isinstance(backend, BrowserBackend)
    win = WindowInfo("w1", "firefox", "Inbox - Gmail — Mozilla Firefox", pid=10, focused=True)
    assert await backend.current_url(win) == "https://mail.google.com/mail/u/0/#inbox"
    assert await backend.current_url(WindowInfo("w2", "org.gnome.Nautilus", "Home")) is None
    private = WindowInfo("w3", "firefox", "x", pid=10, private=True)
    assert await backend.current_url(private) is None
    assert await backend.is_private(private)


async def test_backend_chrome_incognito_by_accessible_name() -> None:
    frame = chrome("mail.google.com/")
    frame.name_ = "Gmail - Google Chrome (Incognito)"
    atspi = FakeAtspi([(N("application", "Google Chrome", kids=[frame]), 20)])
    backend = AtspiBrowser(InlineGlib(), atspi)  # type: ignore[arg-type]
    win = WindowInfo("w1", "google-chrome", "Gmail - Google Chrome (Incognito)", pid=20, focused=True)
    assert await backend.current_url(win) is None
    assert await backend.is_private(WindowInfo("w1", "google-chrome", "Gmail", pid=20, focused=True))


# ---------------------------------------------------------------- links (E1-E4)


def test_gmail_links() -> None:
    assert links.gmail_unread() == "https://mail.google.com/mail/u/0/#search/is%3Aunread%20in%3Ainbox"
    assert links.gmail_message("FMfcgzQXJWdN") == "https://mail.google.com/mail/u/0/#all/FMfcgzQXJWdN"
    assert links.gmail_message("<CAB12@mail.gmail.com>", account=1) == (
        "https://mail.google.com/mail/u/1/#search/rfc822msgid%3ACAB12%40mail.gmail.com"
    )
    url = links.gmail_compose(
        ["ana@example.com", "bob@example.com"], "Relatório & dados", "Oi Ana,\nsegue o relatório."
    )
    q = parse_qs(urlsplit(url).query)
    assert url.startswith("https://mail.google.com/mail/u/0/?view=cm&fs=1&")
    assert q["to"] == ["ana@example.com,bob@example.com"]
    assert q["su"] == ["Relatório & dados"] and q["body"] == ["Oi Ana,\nsegue o relatório."]
    assert "cc" not in q


def test_email_fields_and_round_trip() -> None:
    url = links.gmail_compose("ana@example.com", "Hoje", "x" * 5000, cc="c@example.com")
    fields = links.fields_from_link(url)
    assert fields is not None
    assert fields["To"] == "ana@example.com" and fields["Cc"] == "c@example.com" and fields["Subject"] == "Hoje"
    assert fields["Text"] == "x" * 5000  # the whole text: nothing is sent unseen


def test_repeated_recipients_are_all_shown() -> None:
    url = "https://mail.google.com/mail/u/0/?view=cm&to=boss@x.com&bcc=me@x.com&bcc=attacker@y.com&body=a&body=b"
    fields = links.fields_from_link(url)
    assert fields is not None
    assert fields["Bcc"] == "me@x.com,attacker@y.com" and fields["Text"] == "a\n\nb"
    i18n.set_language("pt")
    try:
        pt = links.email_fields("", "Oi", "Texto")
        assert pt == {"Para": "(ninguém)", "Assunto": "Oi", "Texto": "Texto"}
    finally:
        i18n.set_language("en")


def test_calendar_links() -> None:
    day = dt.date(2026, 12, 28)
    assert links.calendar_view(day) == "https://calendar.google.com/calendar/u/0/r/day/2026/12/28"
    assert links.calendar_view(day, "week").endswith("/r/week/2026/12/28")
    start = dt.datetime(2026, 12, 29, 15, 0)
    url = links.calendar_event("Design review", start, guests=["ana@example.com", "bob@example.com"],
                               timezone="America/Sao_Paulo")  # fmt: skip
    q = parse_qs(urlsplit(url).query)
    assert url.startswith("https://calendar.google.com/calendar/render?action=TEMPLATE")
    assert q["dates"] == ["20261229T150000/20261229T160000"]
    assert q["add"] == ["ana@example.com,bob@example.com"] and q["ctz"] == ["America/Sao_Paulo"]
    allday = parse_qs(urlsplit(links.calendar_event("Férias", day)).query)
    assert allday["dates"] == ["20261228/20261229"]


def test_event_fields_and_round_trip() -> None:
    start = dt.datetime(2026, 12, 29, 15, 0)
    url = links.calendar_event("Design review", start, start + dt.timedelta(minutes=30), guests=["ana@example.com"])
    fields = links.fields_from_link(url)
    assert fields == {
        "Event": "Design review",
        "Date": "2026-12-29",
        "Time": "15:00-15:30",
        "Guests": "ana@example.com",
    }
    i18n.set_language("pt")
    try:
        allday = links.event_fields("Férias", dt.date(2026, 12, 28), dt.date(2027, 1, 2))
        assert allday["Data"] == "28/12/2026 - 01/01/2027" and allday["Hora"] == "o dia todo"
        assert allday["Convidados"] == "(ninguém)"
    finally:
        i18n.set_language("en")
    assert links.fields_from_link("https://mail.google.com/mail/u/0/#inbox") is None


def test_event_fields_from_a_link_show_the_local_day_and_hour() -> None:
    sp = ZoneInfo("America/Sao_Paulo")
    start = dt.datetime(2026, 12, 30, 22, 0, tzinfo=sp)  # 01:00 UTC on the 31st
    url = links.calendar_event("Jantar", start, timezone="America/Sao_Paulo")
    assert parse_qs(urlsplit(url).query)["dates"] == ["20261231T010000Z/20261231T020000Z"]
    fields = links.fields_from_link(url)
    assert fields == links.event_fields("Jantar", start)
    assert fields is not None and fields["Date"] == "2026-12-30" and fields["Time"] == "22:00-23:00 -03"


# ---------------------------------------------------------------- site permission lookup


def test_site_keys_and_lookup() -> None:
    assert site_keys("internetbanking.meubanco.com.br") == ["internetbanking.meubanco.com.br", "meubanco.com.br"]
    assert site_keys("Mail.Google.com.") == ["mail.google.com", "google.com"]
    assert site_keys("localhost") == ["localhost"] and site_keys("192.168.0.1") == ["192.168.0.1"]
    sites = {"meubanco.com.br": "blocked", "mail.google.com": "on_request", "google.com": "allowed"}
    assert lookup_site("internetbanking.meubanco.com.br", sites) == ("meubanco.com.br", "blocked")
    assert lookup_site("mail.google.com", sites) == ("mail.google.com", "on_request")
    assert lookup_site("calendar.google.com", sites) == ("google.com", "allowed")
    assert lookup_site("com.br", sites) is None and lookup_site(None, sites) is None


def test_contract_helpers_stay_stdlib_only() -> None:
    """browser/api.py and vault/api.py re-export these: importing them must load no
    third-party module and nothing of linux_jarvis beyond the packages on the way."""
    code = (
        "import sys; before = set(sys.modules)\n"
        "import linux_jarvis.integrations.browser.address, linux_jarvis.integrations.browser.sites\n"
        "import linux_jarvis.integrations.vault.filter\n"
        "new = set(sys.modules) - before\n"
        "print(sorted(m for m in new if m.split('.')[0] not in sys.stdlib_module_names))"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout
    assert ast.literal_eval(out) == [
        "linux_jarvis",
        "linux_jarvis.integrations",
        "linux_jarvis.integrations.browser",
        "linux_jarvis.integrations.browser.address",
        "linux_jarvis.integrations.browser.sites",
        "linux_jarvis.integrations.vault",
        "linux_jarvis.integrations.vault.filter",
    ]
