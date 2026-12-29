from __future__ import annotations

import inspect

import pytest

from linux_jarvis import brand, errors, i18n


def test_detect_follows_the_locale() -> None:
    assert i18n.detect({"LANG": "pt_BR.UTF-8"}) == "pt"
    assert i18n.detect({"LC_ALL": "en_US.UTF-8", "LANG": "pt_BR.UTF-8"}) == "en"
    assert i18n.detect({"LANG": "C"}) == "en"
    assert i18n.detect({}) == "en"


def test_set_language_choice_and_auto(monkeypatch: pytest.MonkeyPatch) -> None:
    assert i18n.set_language("pt") == "pt"
    monkeypatch.setenv("LC_ALL", "pt_PT.UTF-8")
    assert i18n.set_language("auto") == "pt"


def test_fallbacks_and_brand_placeholders() -> None:
    i18n.register("test", {"en": {"test.hi": "Hi from {name}, run {slug} {x}"}})
    i18n.set_language("pt")
    assert i18n.t("test.hi", x="now") == f"Hi from {brand.NAME}, run {brand.SLUG} now"
    assert i18n.t("test.missing-key") == "test.missing-key"
    assert i18n.t("test.hi") == f"Hi from {brand.NAME}, run {brand.SLUG} {{x}}"


def test_every_english_string_has_portuguese() -> None:
    en, pt = i18n._catalogs["en"], i18n._catalogs["pt"]
    core = {k for k in en if not k.startswith("test.")}
    assert sorted(core - set(pt)) == []


def test_catalogs_never_hard_code_the_brand() -> None:
    for lang in ("en", "pt"):
        for key, value in i18n._catalogs[lang].items():
            assert brand.NAME not in value, key


FACTORIES = [
    (name, fn)
    for name, fn in inspect.getmembers(errors, inspect.isfunction)
    if fn.__module__ == errors.__name__ and not name.startswith("_")
]


@pytest.mark.parametrize("lang", ["en", "pt"])
@pytest.mark.parametrize(("name", "factory"), FACTORIES)
def test_every_error_says_what_happened_and_how_to_fix(lang: str, name: str, factory: object) -> None:
    i18n.set_language(lang)
    params = inspect.signature(factory).parameters  # type: ignore[arg-type]
    args = ["x" if p.annotation in ("str", "object") else 1.5 for p in params.values()]
    err = factory(*args)  # type: ignore[operator]
    assert isinstance(err, errors.JarvisError)
    assert err.what and err.fix and err.what != err.fix
    assert not err.what.startswith("error.") and not err.fix.startswith("error.")
    wire = err.to_wire()
    assert errors.JarvisError.from_wire(wire).to_wire() == wire
    assert err.what in err.render() and err.fix in err.render()


def test_not_built_translates_feature_keys() -> None:
    i18n.set_language("pt")
    assert "Comandos e terminais" in errors.not_built("feature.shell").what
