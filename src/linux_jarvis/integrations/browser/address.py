"""Read the tab address from the browser's own address bar through Atspi (plan 2013-2016),
and tell private windows apart (plan 332, 846, 3251).

The search works on a tiny node interface (``Node``) so it can be tested without a
desktop; ``AtspiNode`` adapts ``Atspi.Accessible`` to it. Everything here runs on the
GLib thread (``ctx.glib.run``), where Atspi lives.

Where the address bar is:

* Firefox: an entry with the DOM id ``urlbar-input`` (Atspi attribute ``id``), named
  "Search or enter address" (localised).
* Chrome, Chromium, Brave, Edge, Vivaldi: an entry named "Address and search bar"
  (localised) in the toolbar, outside the page.

The page itself (``document web``/``document frame``) is never searched: a page could
draw a fake address bar. When the bar has the focus the user may be typing in it, so its
text is not trusted and the address is unknown.

The bar alone is not enough: text typed into it stays there after the focus moves back
to the page, while the tab is still on the old page, and Chrome hides the scheme and
"www.". So the address returned is the URL of the tab's top document, which the browser
sets and the page cannot (Gecko's document attribute ``DocURL``, Chromium's ``URI``), and
only when its host agrees with the bar. A mismatch, or no readable document, means the
address is unknown (verified in headless GNOME, Firefox and Chrome).
"""

from __future__ import annotations

import encodings.idna
import re
from collections.abc import Iterable, Iterator, Mapping
from typing import Protocol
from urllib.parse import urlsplit

#: Visible elements walked at most (plan 1964: the reader stops at 900).
MAX_NODES = 900

#: Whole words of an app id or name ("org.mozilla.firefox", "Google Chrome",
#: "microsoft-edge", "app.zen_browser.zen"). Never substrings: "Ledger Live" is no Edge.
_GECKO_HINTS = frozenset({"firefox", "firefoxdeveloperedition", "librewolf", "waterfox", "zen"})
_CHROMIUM_HINTS = frozenset({"chrome", "chromium", "brave", "edge", "msedge", "vivaldi", "opera"})
_BROWSER_HINTS = _GECKO_HINTS | _CHROMIUM_HINTS | {"epiphany"}
_WORD = re.compile(r"[a-z0-9]+")

#: Accessible names of the address bar, lowercased (en, pt-BR, pt-PT, es).
ADDRESS_NAMES = frozenset(
    {
        "search or enter address",
        "pesquisar ou digitar endereço",
        "pesquisar ou inserir endereço",
        "buscar o introducir dirección",
        "address and search bar",
        "barra de endereço e de pesquisa",
        "barra de endereço e pesquisa",
        "barra de direcciones y de búsqueda",
        "address bar",
        "barra de endereço",
        "location",
    }
)
_ENTRY_ROLES = frozenset({"entry", "text", "editbar", "combo box"})
_PAGE_ROLES = frozenset({"document web", "document frame", "embedded"})
_DOC_ROLES = frozenset({"document web", "document frame"})
_SCHEME = re.compile(r"^[a-z][a-z0-9+.\-]*:", re.I)
_OPAQUE = re.compile(r"^[a-z][a-z0-9+.\-]*:(?!\d)", re.I)  # a scheme, not "host:port"
_HOSTLIKE = re.compile(
    r"^(?:(?:[a-z0-9\-]+\.)+[a-z0-9\-]{2,}|\d{1,3}(?:\.\d{1,3}){3}|localhost|\[[0-9a-f:]+\])(?::\d+)?(?:[/?#].*)?$",
    re.I,
)

#: Private window markers in the window title or the frame's accessible name.
#: Firefox: "... — Mozilla Firefox Private Browsing", "... Navegação privativa ...".
#: Chrome: "... - Google Chrome (Incognito)", "(Modo anônimo)" (pt-BR, seen in headless GNOME);
#: Edge: "[InPrivate]".
_PRIVATE = re.compile(
    r"private browsing|navega[çc][ãa]o privativa|navega[çc][ãa]o privada|navegaci[óo]n privada"
    r"|navigation privée|privater modus"
    r"|[(\[]\s*(?:incognito|an[ôo]nim[ao]|modo an[ôo]nimo|navega[çc][ãa]o an[ôo]nima"
    r"|inc[óo]gnito|inprivate|private)\s*[)\]]",
    re.I,
)


class Node(Protocol):
    """The part of an accessible element the address search needs."""

    def role(self) -> str: ...
    def name(self) -> str: ...
    def attributes(self) -> Mapping[str, str]: ...
    def showing(self) -> bool: ...
    def focused(self) -> bool: ...
    def text(self) -> str: ...
    def children(self) -> Iterable[Node]: ...
    def document_url(self) -> str:
        """URL the browser set on a document element ("" when none)."""
        ...


def _words(app: str) -> set[str]:
    return set(_WORD.findall(app.lower()))


def is_browser(app: str) -> bool:
    return bool(_words(app) & _BROWSER_HINTS)


def is_chromium(app: str) -> bool:
    return bool(_words(app) & _CHROMIUM_HINTS)


def is_gecko(app: str) -> bool:
    return bool(_words(app) & _GECKO_HINTS)


def is_private_window(app: str, *names: str) -> bool:
    """True when the title or accessible name marks a private/incognito window.

    Only the last 80 characters of each name are checked, where the browser puts the
    marker. A page title that happens to hold a marker makes a normal window count as
    private: that only hides the window, which is the safe side.
    """
    if not is_browser(app):
        return False
    return any(_PRIVATE.search(n[-80:]) for n in names if n)


def looks_like_address(text: str) -> bool:
    text = text.strip()
    if not text or " " in text or len(text) > 4096:
        return False
    return bool(_SCHEME.match(text)) or bool(_HOSTLIKE.match(text))


def host_of(address: str | None) -> str | None:
    """Lowercase ASCII (punycode) host of an address; None for about:, data:, file:..."""
    if not address:
        return None
    address = address.strip()
    if "://" not in address and _OPAQUE.match(address):
        return None
    try:
        host = urlsplit(address if "//" in address else f"//{address}").hostname
    except ValueError:
        return None
    host = (host or "").rstrip(".").lower()
    if not host or any(c.isspace() for c in host):
        return None
    try:
        return ".".join(encodings.idna.ToASCII(label).decode("ascii") if label else "" for label in host.split("."))
    except UnicodeError:
        return None


def _walk(root: Node, pages: list[Node] | None = None) -> Iterator[Node]:
    """Visible elements outside the page content, depth first, capped at MAX_NODES.
    The visible top documents met on the way (never their insides, so never an iframe)
    are added to ``pages``."""
    stack: list[Node] = [root]
    seen = 0
    while stack and seen < MAX_NODES:
        node = stack.pop()
        seen += 1
        try:
            if node is not root and not node.showing():
                continue
            role = node.role().lower()
            if role in _PAGE_ROLES:
                if pages is not None and role in _DOC_ROLES and node is not root:
                    pages.append(node)
                continue
            yield node
            kids = list(node.children())
        except Exception:  # noqa: S112 - a dead or slow element: skip it (GLib.Error, LoopTimeout...)
            continue
        stack.extend(reversed(kids))


def _score(node: Node) -> int:
    """How sure we are that ``node`` is the address bar (0 = not at all)."""
    try:
        if node.role().lower() not in _ENTRY_ROLES:
            return 0
        attrs = {k.lower(): str(v).lower() for k, v in node.attributes().items()}
        name = node.name().strip().lower()
    except Exception:
        return 0
    if attrs.get("id") == "urlbar-input":
        return 3
    if "omnibox" in attrs.get("class", "") or "omnibox" in attrs.get("id", ""):
        return 3
    if name in ADDRESS_NAMES:
        return 2
    return 1


def find_address(frame: Node) -> str | None:
    """The address of the tab shown in the browser window ``frame``, or None when unknown.

    It is the URL of the tab's top document, returned only when its host equals the host
    in the address bar (Chrome's hidden "www." is allowed). Text typed into the bar but
    not loaded, a focused bar, or a window without a readable document: None.
    """
    pages: list[Node] = []
    bar = _bar_address(frame, pages)
    bar_host = host_of(bar)
    if bar_host is None:
        return None
    for page in pages:
        try:
            url = page.document_url().strip()
        except Exception:  # noqa: S112 - a dead or slow element: skip it
            continue
        page_host = host_of(url) if "://" in url else None
        if page_host is not None and page_host in (bar_host, f"www.{bar_host}"):
            return url
    return None


def _bar_address(frame: Node, pages: list[Node]) -> str | None:
    """The text of the browser's own address bar (not trusted alone: see find_address)."""
    best: Node | None = None
    best_score = 0
    entries: list[Node] = []
    for node in _walk(frame, pages):
        score = _score(node)
        if score == 1:
            entries.append(node)
        if score > best_score:
            best, best_score = node, score
    if best_score >= 2 and best is not None:
        return _address_of(best)
    # No known bar (another language or browser): the first entry outside the page whose
    # text is an address.
    for node in entries:
        if (text := _address_of(node)) is not None:
            return text
    return None


def _address_of(node: Node) -> str | None:
    try:
        if node.focused():
            return None  # the user may be typing a new address: not the tab's address
        text = node.text().strip()
    except Exception:
        return None
    return text if looks_like_address(text) else None


# ---------------------------------------------------------------- Atspi adapter


class AtspiNode:
    """``Node`` over ``Atspi.Accessible``. Use only on the GLib thread."""

    __slots__ = ("_atspi", "_e")

    def __init__(self, atspi: object, element: object) -> None:
        self._atspi = atspi
        self._e = element

    def role(self) -> str:
        return str(self._e.get_role_name() or "")  # type: ignore[attr-defined]

    def name(self) -> str:
        return str(self._e.get_name() or "")  # type: ignore[attr-defined]

    def attributes(self) -> Mapping[str, str]:
        attrs = self._e.get_attributes()  # type: ignore[attr-defined]
        return dict(attrs) if attrs else {}

    def _has(self, state: str) -> bool:
        st = getattr(self._atspi.StateType, state)  # type: ignore[attr-defined]
        return bool(self._e.get_state_set().contains(st))  # type: ignore[attr-defined]

    def showing(self) -> bool:
        return self._has("SHOWING")

    def focused(self) -> bool:
        return self._has("FOCUSED")

    def text(self) -> str:
        # Call the interface function unbound: e.get_text_iface().get_text() hits the
        # deprecated Accessible.get_text (libraries-desktop-audio.md, section 8).
        return str(self._atspi.Text.get_text(self._e, 0, -1) or "")  # type: ignore[attr-defined]

    def document_url(self) -> str:
        doc = self._atspi.Document  # type: ignore[attr-defined]
        for key in ("DocURL", "URI"):  # Gecko, Chromium
            try:
                value = doc.get_document_attribute_value(self._e, key)
            except Exception:  # noqa: S112 - no Document interface, or another browser's key
                continue
            if value:
                return str(value)
        return ""

    def children(self) -> Iterator[AtspiNode]:
        n = self._e.get_child_count()  # type: ignore[attr-defined]
        for i in range(n):
            child = self._e.get_child_at_index(i)  # type: ignore[attr-defined]
            if child is not None:
                yield AtspiNode(self._atspi, child)
