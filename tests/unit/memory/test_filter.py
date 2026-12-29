from __future__ import annotations

import pytest

from linux_jarvis.memory.filter import cnpj_valid, cpf_valid, secret_kind

REFUSED = [
    ("a senha do wifi é batata123", "password"),
    ("my password is hunter22", "password"),
    ("senha: Xy9!abc", "password"),
    ("o código de verificação é 482913", "code"),
    ("2FA code 123456", "code"),
    ("token ghp_abcdefghijklmnopqrstuvwxyz0123", "code"),
    ("chave sk-proj-abcdefghijklmnop1234", "code"),
    ("cartão 4111 1111 1111 1111", "card"),
    ("card 5555-5555-5555-4444", "card"),
    ("meu CPF é 529.982.247-25", "document"),
    ("52998224725", "document"),
    ("CNPJ da empresa 11.222.333/0001-81", "document"),
    ("11222333000181", "document"),
    ("RG 12.345.678-9", "document"),
    ("meu rg é 123456789", "document"),
    ("passaporte AB123456 e número 1234567", "document"),
    ("senha hunter22", "password"),
    ("password hunter2", "password"),
    ("minha senha Xy!9abc", "password"),
]

ALLOWED = [
    "the Wi-Fi password is in Bitwarden",
    "a senha do wifi fica no cofre",
    "Ana is the designer of the site project",
    "a reunião de segunda é às 10h",
    "projects live in /home/ana/code/site-2024/frontend",
    "ligar para a Ana no 11987654321",
    "o pedido 2024 chegou",
    "the meeting is in room 402",
    "troquei minha senha nova ontem",
    "Ana prefere senha forte",
    "senha do banco fica no cofre",
]


@pytest.mark.parametrize(("text", "kind"), REFUSED)
def test_refuses_secrets(text: str, kind: str) -> None:
    assert secret_kind(text) == f"memory.secret.{kind}"


@pytest.mark.parametrize("text", ALLOWED)
def test_allows_ordinary_text(text: str) -> None:
    assert secret_kind(text) is None


def test_document_check_digits() -> None:
    assert cpf_valid("52998224725") and not cpf_valid("52998224724") and not cpf_valid("11111111111")
    assert cnpj_valid("11222333000181") and not cnpj_valid("11222333000182")
