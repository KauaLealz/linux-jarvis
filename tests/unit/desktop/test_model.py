from __future__ import annotations

from linux_jarvis.desktop.model import Element, Listing, changes, header


def plan_listing() -> Listing:
    """The plan's example (1804-1809): numbers are positions in the walk."""
    els = [Element("", "") for _ in range(200)]
    els[128] = Element("checkbox", "Aceito os termos", checked=False)
    els[129] = Element("button", "Salvar", actions=("click",))
    els[144] = Element("field", "Nome", value="", editable=True)
    els[146] = Element("field", "E-mail", value="", editable=True)
    for i in range(150, 173):
        els[i] = Element("text", f"linha {i}", value=f"linha {i}")
    return Listing(header("Firefox", "Cadastro — Mozilla Firefox", "clientes.exemplo.com"), "Cadastro", els)


def test_render_matches_the_plan_format() -> None:
    text, count, more = plan_listing().render(limit=4)
    assert text.splitlines() == [
        "window: Firefox | Cadastro | clientes.exemplo.com",
        '[129] checkbox "Aceito os termos" off',
        '[130] button "Salvar"',
        '[145] field "Nome" value=""',
        '[147] field "E-mail" value=""',
        "... 23 more. Use find to filter.",
    ]
    assert (count, more) == (4, 23)


def test_find_is_accent_and_case_insensitive() -> None:
    text, count, _ = plan_listing().render(find="aceito")
    assert count == 1 and "Aceito os termos" in text
    text, count, _ = plan_listing().render(find="e-MAIL")
    assert count == 1
    text, count, _ = plan_listing().render(find="nada")
    assert count == 0 and 'nothing matches "nada"' in text


def test_password_value_is_hidden_and_gtk4_duplicates_collapse() -> None:
    els = [
        Element("button", "x", actions=("click",)),
        Element("toggle", "x", checked=False, parent=1, actions=("click",)),
        Element("text", "x", value="x", parent=2),
        Element("field", "Senha", password=True, editable=True),
    ]
    text, count, _ = Listing("window: App", "App", els).render()
    assert text.splitlines()[1:] == ['[2] toggle "x" off', '[4] field "Senha" value=<hidden>']
    assert count == 2


def test_header_drops_the_app_name_from_the_title() -> None:
    assert header("Mozilla Firefox", "Inbox — Mozilla Firefox") == "window: Mozilla Firefox | Inbox"
    assert header("Calculadora", "Calculadora") == "window: Calculadora"


def test_changes_values_keep_numbers_and_new_elements_reshape() -> None:
    a = Listing("h", "T", [Element("field", "Nome", value="", editable=True), Element("button", "Ok")])
    b = Listing("h", "T", [Element("field", "Nome", value="Maria", editable=True), Element("button", "Ok")])
    text, reshaped = changes(a, b)
    assert text == '[1] field "Nome" value="Maria"' and not reshaped
    c = Listing("h", "T2", [*b.elements, Element("alert", "Salvo!")])
    text, reshaped = changes(b, c)
    assert reshaped and 'title "T2"' in text and '1 new: [3] alert "Salvo!"' in text
    assert changes(a, a) == ("", False)


def test_partial_and_capped_reads_say_so() -> None:
    lst = Listing("window: X", "X", [Element("button", "a")], capped=True, partial="the app did not respond")
    text, _, _ = lst.render()
    assert "stopped reading at 900" in text and "the app did not respond" in text
