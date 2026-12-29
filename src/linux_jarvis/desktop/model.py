"""The numbered list of a window: elements, rendering and what changed (plan 1794-1809).

Pure Python (no gi): ``atspi.py`` fills ``Element`` objects on the GLib thread, this
module turns them into the text Claude reads and compares two reads.

    window: Firefox | Cadastro | clientes.exemplo.com
    [129] checkbox "Aceito os termos" off
    [130] button "Salvar"
    [145] field "Nome" value=""
    ... 23 more. Use find to filter.

The number is the element's position in the walk of visible elements, so it stays the
same while the window keeps its shape. It is valid until the next read.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass, field

#: Lines printed per read. shortcut: fixed cap chosen to keep a read near 900 tokens
#: (plan 2298); evolve to a token budget per window size if Claude asks for find often.
MAX_LINES = 120
#: Characters kept of one element's text.
MAX_TEXT = 300
#: The walk stops at this many visible elements (plan 1965).
WALK_CAP = 900

HIDDEN = "<hidden>"

#: Short role names Claude sees, from at-spi role names.
ROLE_NAMES: Mapping[str, str] = {
    "push button": "button",
    "button": "button",
    "toggle button": "toggle",
    "check box": "checkbox",
    "check menu item": "checkbox",
    "radio button": "radio",
    "radio menu item": "radio",
    "entry": "field",
    "password text": "field",
    "text": "field",  # editable text areas; non-editable ones become "text" below
    "spin button": "field",
    "editbar": "field",
    "combo box": "combo",
    "menu item": "menuitem",
    "menu": "menu",
    "link": "link",
    "page tab": "tab",
    "list item": "item",
    "tree item": "item",
    "table cell": "cell",
    "slider": "slider",
    "label": "text",
    "static": "text",
    "paragraph": "text",
    "caption": "text",
    "heading": "heading",
    "image": "image",
    "icon": "image",
    "alert": "alert",
    "dialog": "dialog",
    "notification": "alert",
    "status bar": "text",
    "terminal": "terminal",
    "document web": "document",
    "document text": "document",
    "progress bar": "progress",
}

#: Roles printed even without a name: the user can act on them.
INTERACTIVE = frozenset(
    {"button", "toggle", "checkbox", "radio", "field", "combo", "menuitem", "link", "tab", "slider"}
)


@dataclass
class Element:
    """One visible element, already read. ``value`` is never set for password fields."""

    role: str  # short role ("button", "field", ...), see ROLE_NAMES
    name: str = ""
    value: str | None = None  # field text, slider value, label text
    checked: bool | None = None  # checkbox, radio, toggle
    password: bool = False
    editable: bool = False
    multiline: bool = False
    focused: bool = False
    enabled: bool = True
    actions: tuple[str, ...] = ()
    raw_role: str = ""
    parent: int = 0  # number of the nearest ancestor (0 = the window)

    def key(self) -> tuple[str, str]:
        """Identity across two reads: role and name (values may change)."""
        return (self.role, self.name)

    def printable(self, parent: Element | None) -> bool:
        if self.role in INTERACTIVE:
            return True
        text = (self.name or self.value or "").strip()
        if not text or self.role in ("", "document", "dialog"):
            return False
        # A label inside a button repeats the button's name.
        return not (parent is not None and parent.name.strip() == text)

    def render(self, number: int) -> str:
        parts = [f"[{number}] {self.role}"]
        label = self.name.strip()
        if label or self.role in INTERACTIVE:
            parts.append(_quote(label))
        if self.role == "field" or self.editable:
            parts.append(f"value={HIDDEN}" if self.password else f"value={_quote(self.value or '')}")
        elif self.value and self.value.strip() and self.value.strip() != label:
            parts.append(_quote(self.value) if not label else f"value={_quote(self.value)}")
        if self.checked is not None:
            parts.append("on" if self.checked else "off")
        if self.focused:
            parts.append("focused")
        if not self.enabled:
            parts.append("disabled")
        return " ".join(parts)


def _quote(text: str) -> str:
    text = " ".join(text.replace("\ufffc", " ").split())
    if len(text) > MAX_TEXT:
        text = text[: MAX_TEXT - 1] + "…"
    return '"' + text.replace('"', "'") + '"'


def fold(text: str) -> str:
    """Case- and accent-insensitive form for ``find``."""
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    return "".join(c for c in decomposed if not unicodedata.combining(c))


@dataclass
class Listing:
    """One read of a window. ``elements[i]`` has number ``i + 1``; ``refs`` holds the
    at-spi objects (opaque here) under the same numbers."""

    header: str  # "window: Firefox | Cadastro"
    title: str
    elements: list[Element] = field(default_factory=list)
    refs: list[object] = field(default_factory=list)
    capped: bool = False  # stopped at WALK_CAP
    partial: str = ""  # why the read is incomplete ("the app did not respond")
    site: str | None = None  # host of the browser tab when it was read

    def shown(self) -> dict[int, Element]:
        """Numbers worth printing, in order. GTK 4 nests a button, a toggle and a label
        with the same name: only the innermost control is printed."""
        out: dict[int, Element] = {}
        for i, el in enumerate(self.elements, start=1):
            parent = self.get(el.parent)
            if not el.printable(parent):
                continue
            if el.role in INTERACTIVE and parent is not None and el.parent in out:
                if parent.role in INTERACTIVE and parent.name.strip() == el.name.strip():
                    del out[el.parent]
            elif el.role not in INTERACTIVE and self._repeats_ancestor(el):
                continue
            out[i] = el
        return out

    def _repeats_ancestor(self, el: Element) -> bool:
        text = (el.name or el.value or "").strip()
        seen = 0
        parent = self.get(el.parent)
        while parent is not None and seen < 4:
            if parent.name.strip() == text:
                return True
            parent, seen = self.get(parent.parent), seen + 1
        return False

    def get(self, number: int) -> Element | None:
        return self.elements[number - 1] if 0 < number <= len(self.elements) else None

    def structure(self) -> tuple[tuple[str, str], ...]:
        return tuple(el.key() for el in self.elements)

    def has_password_field(self) -> bool:
        return any(el.password for el in self.elements)

    def render(self, find: str | None = None, *, limit: int = MAX_LINES) -> tuple[str, int, int]:
        """Text, lines printed, lines left out."""
        rows = [el.render(n) for n, el in self.shown().items()]
        if find:
            needle = fold(find)
            rows = [r for r in rows if needle in fold(r)]
        more = max(0, len(rows) - limit)
        lines = [self.header, *rows[:limit]]
        if find and not rows:
            lines.append(f'nothing matches "{find}".')
        if more:
            lines.append(f"... {more} more. Use find to filter.")
        if self.capped:
            lines.append(f"(stopped reading at {WALK_CAP} elements; use find or scroll)")
        if self.partial:
            lines.append(f"({self.partial}; this list may be incomplete)")
        return "\n".join(lines), min(len(rows), limit), more


def header(app_label: str, title: str, site: str | None = None) -> str:
    """``window: Firefox | Cadastro | clientes.exemplo.com``. Drops the app name the title
    repeats at its end ("Cadastro — Mozilla Firefox")."""
    clean = title.strip()
    for sep in (" — ", " - ", " – "):
        head, _, tail = clean.rpartition(sep)
        if head and app_label and fold(app_label) in fold(tail):
            clean = head.strip()
            break
    parts = [app_label or "app"]
    if clean and fold(clean) != fold(app_label):
        parts.append(clean)
    if site and site not in clean:
        parts.append(site)
    return "window: " + " | ".join(p for p in parts if p)


def changes(before: Listing, after: Listing) -> tuple[str, bool]:
    """What changed between two reads of a window, and whether its shape changed
    (then the old numbers are no longer valid and the new list must be returned)."""
    notes: list[str] = []
    if before.title != after.title:
        notes.append(f"title {_quote(after.title)}")
    reshaped = before.structure() != after.structure()
    shown_after = after.shown()
    if reshaped:
        # Pair elements by role and name, in order; report values that changed.
        olds: dict[tuple[str, str], list[tuple[int, Element]]] = {}
        for n, el in enumerate(before.elements, start=1):
            olds.setdefault(el.key(), []).append((n, el))
        new: list[str] = []
        for n, el in enumerate(after.elements, start=1):
            pair = olds.get(el.key())
            if pair:
                _, old = pair.pop(0)
                if n in shown_after and _state(old) != _state(el):
                    notes.append(el.render(n))
            elif n in shown_after:
                new.append(el.render(n))
        if new:
            notes.append(f"{len(new)} new: " + ", ".join(new[:5]) + (", ..." if len(new) > 5 else ""))
        shown_before = before.shown()
        gone = sum(1 for left in olds.values() for n, _ in left if n in shown_before)
        if gone:
            notes.append(f"{gone} gone")
        return _cap(notes) or "the window changed", True
    for n, (a, b) in enumerate(zip(before.elements, after.elements, strict=True), start=1):
        if _state(a) != _state(b) and n in shown_after:
            notes.append(b.render(n))
    return _cap(notes), False


def _state(el: Element) -> tuple[object, ...]:
    return (el.value, el.checked, el.enabled)


def _cap(notes: list[str], limit: int = 10) -> str:
    if len(notes) > limit:
        notes = [*notes[:limit], f"and {len(notes) - limit} more"]
    return "; ".join(notes)


def signature(listing: Listing) -> tuple[object, ...]:
    """Cheap equality key for the "did it change?" poll."""
    return (listing.title, tuple((e.role, e.name, e.value, e.checked, e.enabled) for e in listing.elements))
