from __future__ import annotations

import pytest

from linux_jarvis.desktop.classify import button_category, classify, keys_category
from linux_jarvis.desktop.model import Element, Listing
from linux_jarvis.policy.types import Category


@pytest.mark.parametrize(
    ("name", "cat"),
    [
        ("Enviar", Category.SEND_CHANGE),
        ("Send", Category.SEND_CHANGE),
        ("Publicar", Category.SEND_CHANGE),
        ("Excluir", Category.SEND_CHANGE),
        ("Mover para a lixeira", Category.SEND_CHANGE),
        ("Instalar", Category.SEND_CHANGE),
        ("Comprar agora", Category.USER_ONLY),
        ("Pagar", Category.USER_ONLY),
        ("Place order", Category.USER_ONLY),
        ("Excluir permanentemente", Category.USER_ONLY),
        ("Compartilhar", Category.USER_ONLY),
        ("Salvar", Category.EDIT),
        ("7", Category.EDIT),
        ("Postar", Category.SEND_CHANGE),
        ("Composição", Category.EDIT),  # "post" only as a whole word
    ],
)
def test_button_names_pt_en(name: str, cat: Category) -> None:
    assert button_category(name) is cat


def listing() -> Listing:
    return Listing(
        "window: Gmail",
        "Gmail",
        [
            Element("field", "Mensagem", editable=True, multiline=True),
            Element("field", "Pesquisar e-mails", editable=True),
            Element("field", "Senha", editable=True, password=True),
            Element("field", "Número do cartão", editable=True),
            Element("button", "Enviar"),
            Element("checkbox", "Lembrar"),
        ],
    )


def cats(steps: list[dict], app: str = "firefox") -> list[Category]:
    return [c.category for c in classify(listing(), steps, app=app)]


def test_enter_in_a_message_field_sends_but_not_in_search() -> None:
    assert cats([{"fill": 1, "text": "oi"}, {"keys": "Return"}]) == [Category.EDIT, Category.SEND_CHANGE]
    assert cats([{"fill": 2, "text": "nota"}, {"keys": "Return"}]) == [Category.EDIT, Category.EDIT]
    assert cats([{"keys": "ctrl+Return"}]) == [Category.SEND_CHANGE]  # nothing focused: stricter


def test_password_and_card_fields_are_user_only() -> None:
    assert cats([{"fill": 3, "text": "x"}, {"fill": 4, "text": "4111"}]) == [Category.USER_ONLY, Category.USER_ONLY]
    shown = classify(listing(), [{"fill": 3, "text": "hunter2"}], app="firefox")[0]
    assert shown.field == ("Senha", "••••")


def test_other_steps() -> None:
    assert cats([{"click": 5}, {"click": 6}, {"click": 99}]) == [
        Category.SEND_CHANGE,
        Category.EDIT,
        Category.SEND_CHANGE,  # unknown element: stricter
    ]
    assert cats([{"scroll": 1}, {"wait": 1}, {"login": True}, {"at": [1, 2]}]) == [
        Category.READ,
        Category.READ,
        Category.LOGIN,
        Category.SEND_CHANGE,
    ]
    assert cats([{"click": 6}], app="org.gnome.Settings") == [Category.SEND_CHANGE]
    assert cats([{"keys": "shift+Delete"}]) == [Category.USER_ONLY]
    pw = [{"password": "copy"}, {"password": "generate"}, {"password": "save"}, {"password": "show"}]
    assert cats(pw) == [Category.LOGIN, Category.SEND_CHANGE, Category.SEND_CHANGE, Category.SENSITIVE]


def focus_list(*els: Element) -> Listing:
    return Listing("window: x", "x", list(els))


def test_keys_take_the_category_of_the_element_that_receives_them() -> None:
    code = Element("field", "Código de verificação", editable=True)
    pay = Element("button", "Pagar", focused=True)
    save = Element("button", "Salvar")
    lst = focus_list(code, pay, save)
    c = lambda steps: [x.category for x in classify(lst, steps, app="org.example.Shop")]  # noqa: E731
    assert c([{"click": 1}, {"keys": "1"}]) == [Category.EDIT, Category.USER_ONLY]  # into a code field
    assert c([{"keys": "space"}]) == [Category.USER_ONLY]  # presses the focused "Pagar"
    assert c([{"keys": "Return"}]) == [Category.USER_ONLY]
    assert c([{"click": 3}, {"keys": "Return"}]) == [Category.EDIT, Category.EDIT]  # "Salvar"
    assert c([{"keys": "Delete"}]) == [Category.SEND_CHANGE]  # outside a text field: to the trash
    assert keys_category("Delete", save, app="org.gnome.Nautilus") is Category.SEND_CHANGE  # to the trash
    assert keys_category("Delete", None, app="org.gnome.Nautilus") is Category.SEND_CHANGE
    text = Element("field", "Nome", editable=True)
    assert keys_category("Delete", text, app="x") is Category.EDIT  # deletes a character
    assert keys_category("ctrl+s", None, app="x") is Category.EDIT


def test_scroll_with_the_mouse_is_not_a_read() -> None:
    lst = focus_list(Element("text", "a"), Element("", "lista", raw_role="list box"))
    cs = [x.category for x in classify(lst, [{"scroll": 1}, {"scroll": 2}], app="x")]
    assert cs == [Category.READ, Category.EDIT]
