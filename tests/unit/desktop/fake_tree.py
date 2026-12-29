"""A fake accessibility tree with the same functions as ``linux_jarvis.desktop.atspi``.

No D-Bus, no desktop: nodes are plain objects. ``FakeTree`` is passed as ``tree=`` to
``DesktopImpl``; ``frames()`` feeds ``Windows(list_frames=...)``.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from linux_jarvis.core.events import EventBus, GLibLoop
from linux_jarvis.desktop import atspi
from linux_jarvis.desktop.apps import AppStore
from linux_jarvis.desktop.backend import DesktopImpl
from linux_jarvis.desktop.bus import SessionBus
from linux_jarvis.desktop.image import Rect
from linux_jarvis.desktop.model import Element
from linux_jarvis.desktop.windows import AppMeta, Windows


@dataclass
class Node:
    el: Element
    children: list[Node] = field(default_factory=list)
    showing: bool = True
    text: str = ""
    editable_ok: bool = True  # set_text works
    paste_ok: bool = True
    box: Rect | None = (10, 10, 20, 20)
    on_click: Callable[[], None] | None = None
    reads: int = 0  # how often the value was fetched

    def snapshot(self) -> Element:
        el = Element(**{k: getattr(self.el, k) for k in self.el.__dataclass_fields__})
        if el.role == "field" and not el.password:
            self.reads += 1
            el.value = self.text
        return el


class FakeWalker:
    def __init__(self, root: Node, cap: int = 900) -> None:
        self.elements: list[Element] = []
        self.refs: list[Node] = []
        self.capped = False
        self.partial = ""
        self.title = root.el.name
        stack = [(c, 0) for c in reversed(root.children)]
        while stack and len(self.elements) < cap:
            node, parent = stack.pop()
            if not node.showing:
                continue
            el = node.snapshot()
            el.parent = parent
            self.elements.append(el)
            self.refs.append(node)
            stack.extend((c, len(self.elements)) for c in reversed(node.children))
        self.capped = bool(stack)

    def step(self, seconds: float = 0.1) -> bool:
        return True


class FakeTree:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        self.clipboard_pastes = 0

    def Walker(self, root: Node, *, cap: int = 900) -> FakeWalker:
        return FakeWalker(root, cap)

    def do_click(self, node: Node) -> str | None:
        self.calls.append(("click", node.el.name))
        if not node.el.actions:
            return None
        if node.on_click:
            node.on_click()
        return node.el.actions[0]

    def do_named(self, node: Node, wanted: tuple[str, ...]) -> str | None:
        hit = next((a for a in wanted if a in node.el.actions), None)
        if hit:
            self.calls.append((hit, node.el.name))
            if node.on_click:
                node.on_click()
        return hit

    def set_text(self, node: Node, text: str) -> bool:
        self.calls.append(("set_text", node.el.name))
        if not node.editable_ok:
            return False
        node.text = text
        return True

    def read_text(self, node: Node) -> str:
        return node.text

    def paste_into(self, node: Node) -> bool:
        self.calls.append(("paste", node.el.name))
        return node.paste_ok

    def focus(self, node: Node) -> bool:
        return True

    def scroll_to(self, node: Node) -> bool:
        self.calls.append(("scroll_to", node.el.name))
        return True

    def extents(self, node: Node) -> Rect | None:
        return node.box


def button(name: str, **kw: Any) -> Node:
    return Node(Element("button", name, actions=("click",)), **kw)


def field_(name: str, text: str = "", **kw: Any) -> Node:
    password = kw.pop("password", False)
    return Node(Element("field", name, editable=True, password=password, raw_role="entry"), text=text, **kw)


def window(title: str, *children: Node) -> Node:
    return Node(Element("", title), list(children))


class FakeClipboard:
    def __init__(self, content: bytes | None = b"user's clipboard") -> None:
        self.content = content
        self.history: list[bytes | None] = []

    async def save(self) -> bytes | None:
        return self.content

    async def set(self, text: str) -> bool:
        self.content = text.encode()
        self.history.append(self.content)
        return True

    async def restore(self, saved: bytes | None) -> None:
        self.content = saved


def wc_win(win_id: int, pid: int, title: str, app: str, focus: bool, rect: Rect) -> dict[str, Any]:
    """One entry of Window Calls' List()."""
    x, y, w, h = rect
    return {
        "id": win_id,
        "pid": pid,
        "title": title,
        "wm_class": app,
        "focus": focus,
        "x": x,
        "y": y,
        "width": w,
        "height": h,
    }


class FakeWC:
    def __init__(self, wins: list[dict[str, Any]] | None = None) -> None:
        self.wins = wins
        self.activated: list[int] = []

    async def available(self) -> bool:
        return self.wins is not None

    async def list(self) -> list[dict[str, Any]]:
        return self.wins or []

    async def activate(self, win_id: int) -> None:
        self.activated.append(win_id)


class FakeResolver:
    def resolve(self, *, wm_class: str = "", name: str = "", pid: int | None = None, app_id: str = "") -> AppMeta:
        app = wm_class or app_id or name
        return AppMeta(app, app.rsplit(".", 1)[-1], terminal=app == "org.gnome.Ptyxis")


@dataclass
class Desk:
    impl: DesktopImpl
    tree: FakeTree
    windows: Windows
    roots: dict[str, tuple[Node, str, int]]  # title -> (root, app, pid)
    glib: GLibLoop
    clipboard: FakeClipboard
    store: AppStore
    bus: EventBus = field(default_factory=EventBus)
    active: str = ""

    def add(self, title: str, root: Node, app: str, pid: int) -> None:
        self.roots[title] = (root, app, pid)
        self.active = title


def build(backends: Any, paths: Any, *, wc: FakeWC | None = None, portal: Any = None, screenshot: Any = None) -> Desk:
    glib = GLibLoop().start()
    tree = FakeTree()
    roots: dict[str, tuple[Node, str, int]] = {}
    holder: dict[str, Desk] = {}

    def frames(_resolver: Any) -> list[tuple[atspi.Frame, AppMeta]]:
        out = []
        for i, (title, (root, app, pid)) in enumerate(roots.items()):
            f = atspi.Frame(
                f"a{pid}.{i}", app, pid, root.el.name or title, title == holder["d"].active, ref=root, role=root.el.role
            )
            out.append((f, AppMeta(app, app.rsplit(".", 1)[-1], terminal=app == "org.gnome.Ptyxis")))
        return out

    store = AppStore(paths.apps_file)
    windows = Windows(
        glib,
        SessionBus(),
        list_frames=frames,
        wc=wc or FakeWC(None),  # type: ignore[arg-type]
        resolver=FakeResolver(),  # type: ignore[arg-type]
        store=store,
    )
    clip = FakeClipboard()
    bus = EventBus()
    impl = DesktopImpl(
        glib=glib,
        backends=backends,
        windows=windows,
        store=store,
        outputs_dir=paths.outputs_dir,
        portal=portal,
        screenshot=screenshot,
        tree=tree,
        clipboard=clip,  # type: ignore[arg-type]
        bus=bus,
    )
    desk = Desk(impl, tree, windows, roots, glib, clip, store, bus)
    holder["d"] = desk
    return desk
