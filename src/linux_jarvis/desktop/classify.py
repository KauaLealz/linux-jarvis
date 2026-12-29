"""Policy category of ``act`` steps, from the elements they touch (plan 1840-1866, 380).

"Clicking Enviar or Comprar counts as sending or paying, not as a common click." Button
names are matched in Portuguese and English, accent- and case-insensitive; in doubt the
stricter category wins. Pure Python: works on the last ``Listing`` of the window.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from linux_jarvis.desktop.model import Element, Listing, fold
from linux_jarvis.policy.types import Category, strictest

#: Words in a button name -> category. Checked on the folded name, as whole words.
_USER_ONLY_WORDS = (
    # pay, buy (plan 386: "Pagar ... só você")
    "pagar", "pague", "pagamento", "comprar", "compre", "finalizar compra", "finalizar pedido",
    "fechar pedido", "assinar", "contratar", "doar", "transferir", "pix",
    "pay", "payment", "buy", "purchase", "checkout", "check out", "place order", "subscribe",
    "donate", "transfer",
    # delete for good, give access
    "excluir permanentemente", "apagar de vez", "apagar permanentemente", "excluir para sempre",
    "esvaziar lixeira", "delete forever", "delete permanently", "permanently delete", "empty trash",
    "dar acesso", "conceder acesso", "compartilhar", "convidar", "tornar administrador",
    "share", "grant access", "invite", "make admin", "make owner",
)  # fmt: skip
_SEND_WORDS = (
    "enviar", "envie", "mandar", "publicar", "postar", "responder a todos", "encaminhar",
    "confirmar", "aceitar", "instalar", "atualizar agora", "aplicar", "excluir", "apagar",
    "remover", "lixeira", "mover para a lixeira", "arquivar", "desinstalar", "agendar envio",
    "send", "publish", "post", "submit", "forward", "confirm", "accept", "install", "update now",
    "apply", "delete", "remove", "trash", "move to trash", "archive", "uninstall", "schedule send",
    "tweet", "reply all",
)  # fmt: skip
#: Field names whose value only the user types (plan 386: master password, a code).
_SECRET_FIELD_WORDS = (
    "senha", "password", "passphrase", "pin", "cvv", "cvc", "codigo de seguranca", "security code",
    "numero do cartao", "card number", "cartao", "credit card", "validade do cartao", "expiry",
    "codigo de verificacao", "verification code", "one-time", "otp", "token", "2fa", "autenticacao",
)  # fmt: skip
_SEARCH_WORDS = ("pesquisar", "pesquisa", "buscar", "busca", "procurar", "search", "find", "filter", "filtrar")
_MESSAGE_WORDS = (
    "mensagem", "message", "escreva", "escrever", "digite", "type a", "write", "comentario", "comment",
    "resposta", "reply", "chat", "compose", "corpo", "body", "post",
)  # fmt: skip

#: Apps where every click changes a setting (plan 1857: "configurações").
SETTINGS_APPS = frozenset({"org.gnome.Settings", "gnome-control-center", "org.gnome.tweaks", "org.gnome.Extensions"})


def _words(text: str, words: Sequence[str]) -> str | None:
    folded = fold(text)
    for w in words:
        if re.search(rf"(?<![a-z0-9]){re.escape(w)}(?![a-z0-9])", folded):
            return w
    return None


def button_category(name: str) -> Category:
    if _words(name, _USER_ONLY_WORDS):
        return Category.USER_ONLY
    if _words(name, _SEND_WORDS):
        return Category.SEND_CHANGE
    return Category.EDIT


def is_secret_field(el: Element) -> bool:
    return el.password or _words(el.name, _SECRET_FIELD_WORDS) is not None


def is_search_field(el: Element) -> bool:
    return el.raw_role in ("search", "search box") or _words(el.name, _SEARCH_WORDS) is not None


def is_message_field(el: Element) -> bool:
    """A field where Enter sends: a message, comment or reply box; any multi-line field
    in doubt, and any single-line field that is not a search box."""
    if is_search_field(el):
        return False
    return el.multiline or _words(el.name, _MESSAGE_WORDS) is not None or el.role == "field"


_SEND_KEYS = re.compile(r"(?:^|\+)(?:return|enter|kp_enter)$")
#: Keys that press the focused button, link or item.
_PRESS_KEYS = re.compile(r"(?:^|\+)(?:return|enter|kp_enter|space)$")
#: Keys that delete the selection: in a file manager or a mail list, to the trash (plan 1855).
_DELETE_KEYS = frozenset({"delete", "del", "kp_delete"})
#: Containers that scroll their content with the mouse wheel: the step needs the portal mouse.
SCROLLERS = frozenset(
    {"scroll pane", "viewport", "list", "list box", "document web", "document text", "table", "tree table", "tree"}
)
_TERMINAL_NAME = re.compile(r"(?<![a-z0-9])terminal(?![a-z0-9])")


def is_text_field(el: Element) -> bool:
    return el.role == "field" or el.editable


def in_terminal(listing: Listing, number: int) -> bool:
    """The element is a terminal, or sits inside one (a terminal pane in VS Code or Builder):
    act never types or clicks there (plan 1912-1914)."""
    el, seen = listing.get(number), 0
    while el is not None and seen < 12:
        if el.role == "terminal" or el.raw_role == "terminal" or _TERMINAL_NAME.search(fold(el.name)):
            return True
        el, seen = listing.get(el.parent), seen + 1
    return False


def focus_of(listing: Listing) -> tuple[int, Element | None]:
    """The focused element of a read (a field first), as (number, element); (0, None) if none."""
    hits = [(n, e) for n, e in enumerate(listing.elements, start=1) if e.focused]
    best = next(((n, e) for n, e in hits if e.role == "field"), None) or (hits[-1] if hits else None)
    return best or (0, None)


def keys_category(keys: str, target: Element | None, *, app: str) -> Category:
    """Category of a ``keys`` step from the element that receives it (plan 1855-1865):
    anything in a password, card or code field is the user's; Enter or space on a button
    counts as that button; Enter in a message field sends; Delete outside a text field
    sends to the trash. Unknown focus: the stricter."""
    if target is not None and is_secret_field(target):
        return Category.USER_ONLY
    cat = Category.EDIT
    for combo in (c for c in fold(keys).split() if c):
        key = combo.rsplit("+", 1)[-1]
        if _SEND_KEYS.search(combo) and (target is None or is_message_field(target)):
            cat = strictest(cat, Category.SEND_CHANGE)
        if _PRESS_KEYS.search(combo) and target is not None and not is_text_field(target):
            cat = strictest(cat, button_category(target.name))
        if key in _DELETE_KEYS and (target is None or not is_text_field(target)):
            cat = strictest(cat, Category.SEND_CHANGE)
        if combo in ("shift+delete", "ctrl+shift+delete", "shift+del", "shift+kp_delete"):
            cat = strictest(cat, Category.USER_ONLY)
    if app in SETTINGS_APPS:
        cat = strictest(cat, Category.SEND_CHANGE)
    return cat


@dataclass(frozen=True)
class StepClass:
    category: Category
    text: str  # "click “Enviar”"
    field: tuple[str, str] | None = None  # shown in the question: label -> value


def classify(listing: Listing | None, steps: Sequence[Mapping[str, Any]], *, app: str) -> list[StepClass]:
    out: list[StepClass] = []
    target: Element | None = focus_of(listing)[1] if listing is not None else None
    for step in steps:
        out.append(_one(listing, step, app=app, focused=target))
        # A fill or a click moves the focus to that element (act focuses a filled field).
        for kind in ("fill", "click"):
            if kind in step and listing is not None:
                target = listing.get(to_int(step[kind]))
    return out


def to_int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _label(el: Element | None, number: int) -> str:
    if el is None:
        return f"element {number}"
    return f"“{el.name.strip()}”" if el.name.strip() else f"{el.role} {number}"


def _one(listing: Listing | None, step: Mapping[str, Any], *, app: str, focused: Element | None) -> StepClass:
    settings = app in SETTINGS_APPS
    if "click" in step:
        n = to_int(step["click"])
        el = listing.get(n) if listing is not None else None
        if el is None:  # unknown element: the stricter one (act will fail the step anyway)
            return StepClass(Category.SEND_CHANGE, f"click element {n}")
        cat = button_category(el.name)
        if el.role in ("checkbox", "radio", "toggle") and is_secret_field(el):
            cat = strictest(cat, Category.EDIT)
        if settings:
            cat = strictest(cat, Category.SEND_CHANGE)
        return StepClass(cat, f"click {_label(el, n)}")
    if "fill" in step:
        n = to_int(step["fill"])
        el = listing.get(n) if listing is not None else None
        text = str(step.get("text", ""))
        if el is None:
            return StepClass(Category.SEND_CHANGE, f"fill element {n}", (f"element {n}", text))
        if is_secret_field(el):
            return StepClass(Category.USER_ONLY, f"fill {_label(el, n)}", (el.name or f"field {n}", "••••"))
        cat = Category.SEND_CHANGE if settings else Category.EDIT
        return StepClass(cat, f"fill {_label(el, n)}", (el.name.strip() or f"field {n}", text))
    if "keys" in step:
        keys = str(step["keys"]).strip()
        return StepClass(keys_category(keys, focused, app=app), f"press {keys}")
    if "scroll" in step:
        n = to_int(step["scroll"])
        el = listing.get(n) if listing is not None else None
        # Scrolling a container's content uses the portal mouse (moves the real pointer).
        cat = Category.READ if el is not None and el.raw_role not in SCROLLERS else Category.EDIT
        return StepClass(cat, f"scroll {_label(el, n)}")
    if "wait" in step:
        return StepClass(Category.READ, f"wait {step['wait']} s")
    if "drag" in step:
        return StepClass(Category.EDIT, f"drag {step['drag']} to {step.get('to')}")
    if "login" in step:
        return StepClass(Category.LOGIN, "fill the saved login")
    if "password" in step:  # S2 (K27): copy reads the vault like a login; the others write to it
        kind = step["password"]
        if kind == "copy":
            return StepClass(Category.LOGIN, "copy the saved password")
        if kind == "generate":
            return StepClass(Category.SEND_CHANGE, "fill a new password and save it in the vault")
        if kind == "save":
            return StepClass(Category.SEND_CHANGE, "save the copied password in the vault")
    if "at" in step:
        # Nothing tells what is under a position on an image: in doubt, the stricter.
        return StepClass(Category.SEND_CHANGE, f"click at {step['at']} on the image")
    return StepClass(Category.SENSITIVE, "unknown step")


def summarize(app_label: str, classes: Sequence[StepClass]) -> str:
    texts = [c.text for c in classes]
    if len(texts) > 4:
        texts = [*texts[:3], f"{len(texts) - 3} more steps"]
    return f"{', '.join(texts)} in {app_label}"
