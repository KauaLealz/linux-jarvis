from __future__ import annotations

import pickle
from dataclasses import dataclass, field

from linux_jarvis.integrations.vault.api import SecretFilter
from linux_jarvis.integrations.vault.filter import (
    VaultSecretFilter,
    cnpj_ok,
    cpf_ok,
    image_must_be_refused,
    luhn_ok,
)

from .conftest import PASSWORD


def test_implements_protocol() -> None:
    assert isinstance(VaultSecretFilter(), SecretFilter)


def test_known_password_removed_everywhere() -> None:
    f = VaultSecretFilter()
    f.learn(bytearray(PASSWORD.encode()))
    text = (
        f'window: Firefox | [12] entry "Password" value {PASSWORD}\n'
        f'{{"password":"{PASSWORD}","again":"x{PASSWORD}y"}}\n'
        f"pasted ({PASSWORD})."
    )
    out = f.redact(text)
    assert PASSWORD not in out
    assert out.count("[redacted:password]") == 4
    assert out.startswith('window: Firefox | [12] entry "Password" value [redacted:password]')


def test_known_password_with_spaces_and_accents() -> None:
    f = VaultSecretFilter()
    secret = "minha senha é ção 42"
    f.learn(secret.encode())
    out = f.redact(f"A senha é: {secret}!")
    assert secret not in out
    assert out == "A senha é: [redacted:password]!"


def test_filter_keeps_no_plaintext() -> None:
    f = VaultSecretFilter()
    pw = bytearray(PASSWORD.encode())
    f.learn(pw)
    blob = pickle.dumps(f.known._by_len) + repr(vars(f.known)).encode()
    assert PASSWORD.encode() not in blob
    assert len(f.known) == 1
    f.learn(pw)  # learning twice keeps one digest
    assert len(f.known) == 1


def test_short_secrets_are_not_tracked() -> None:
    f = VaultSecretFilter()
    f.learn(b"abc")
    assert len(f.known) == 0
    assert f.redact("abc abc") == "abc abc"


REALISTIC = {
    "aws": ("export AWS_ACCESS_KEY_ID=AKIAIOSFODNN7EXAMPLE", "AKIAIOSFODNN7EXAMPLE"),
    "github": ("token ghp_aBcDeFgHiJkLmNoPqRsTuVwXyZ0123456789 found", "ghp_aBcDeFgHiJkLmNoPqRsTuVwXyZ0123456789"),
    "anthropic": ("ANTHROPIC_API_KEY sk-ant-api03-abcdefghijklmnopqrstuvwxyz0123", "sk-ant-api03-abcdefghij"),
    "openai": ("key: sk-proj-abcdefghijklmnopqrstuvwx1234", "sk-proj-abcdefghijklmnopqrstuvwx1234"),
    # split so GitHub push protection does not take the made-up key for a real one
    "stripe": ("live key sk_" + "live_51Habcdefghijklmnop", "sk_" + "live_51Habcdefghijklmnop"),
    "google": ("AIzaSyA-abcdefghijklmnopqrstuvwxyz12345 is the key", "AIzaSyA-abcdefghijklmnopqrstuvwxyz12345"),
    "slack": ("xoxb-123456789012-abcdefghijkl", "xoxb-123456789012-abcdefghijkl"),
    "jwt": (
        "Authorization header eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0."
        "dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U",
        "eyJhbGciOiJIUzI1NiJ9",
    ),
    "bearer": ("curl -H 'Authorization: Bearer abcdef0123456789abcdef0123'", "abcdef0123456789abcdef0123"),
    "assign": ('DB_PASSWORD="correct horse battery"', "correct horse battery"),
    "senha": ("senha: Tr0ub4dor&3 (não compartilhe)", "Tr0ub4dor&3"),
    "url": ("postgres://app:s3cr3tP4ss@db.local:5432/app", "s3cr3tP4ss"),
    "code_pt": ("Seu código de verificação é 482913. Não compartilhe.", "482913"),
    "code_en": ("Your verification code is: 7731", "7731"),
    "google_code": ("G-582941 is your Google verification code", "582941"),
    "card": ("Cartão 4111 1111 1111 1111 validade 12/29", "4111 1111 1111 1111"),
    "card_dash": ("card 5500-0000-0000-0004 ok", "5500-0000-0000-0004"),
    "cpf": ("CPF 529.982.247-25 do cliente", "529.982.247-25"),
    "cpf_bare": ("cpf=52998224725", "52998224725"),
    "cnpj": ("CNPJ: 11.222.333/0001-81", "11.222.333/0001-81"),
    "cnpj_bare": ("empresa 11222333000181 ltda", "11222333000181"),
}


def test_generic_secrets_on_realistic_texts() -> None:
    f = VaultSecretFilter()
    for name, (text, secret) in REALISTIC.items():
        out = f.redact(text)
        assert secret not in out, f"{name}: {out}"
        assert "[redacted:" in out, name


def test_private_key_block() -> None:
    text = (
        "before\n-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNzaC1rZXktdjEAAAA\nAAAA\n"
        "-----END OPENSSH PRIVATE KEY-----\nafter"
    )
    out = VaultSecretFilter().redact(text)
    assert out == "before\n[redacted:private key]\nafter"
    cut = VaultSecretFilter().redact("x -----BEGIN RSA PRIVATE KEY-----\nMIIEow truncated")
    assert "MIIEow" not in cut


def test_ordinary_text_is_untouched() -> None:
    text = (
        "Reunião com a Ana amanhã às 14:00, sala 302. O pedido 12345 chegou em 2026.\n"
        "The source code from 2026 is on page 4. Call (11) 3456-7890. Total R$ 1.234,56.\n"
        "Invalid card 4111 1111 1111 1112 and CPF 111.111.111-11 and 123.456.789-00."
    )
    assert VaultSecretFilter().redact(text) == text


def test_dates_and_times_are_not_cards() -> None:
    f = VaultSecretFilter()
    for text in ("de 2026-11-29 2026-12-02", "remind at 2026-12-29T15:00", "2026-12-29 15:00:00.123456"):
        assert f.redact(text) == text
    # a real card next to a date is still caught
    assert f.redact("2026-12-29 4111 1111 1111 1111") == "2026-12-29 [redacted:card]"


def test_validators() -> None:
    assert luhn_ok("4111111111111111") and not luhn_ok("4111111111111112")
    assert cpf_ok("52998224725") and not cpf_ok("52998224724") and not cpf_ok("11111111111")
    assert cnpj_ok("11222333000181") and not cnpj_ok("11222333000182")


@dataclass
class El:
    role: str
    showing: bool = True
    attributes: dict[str, str] = field(default_factory=dict)


def test_image_refused_when_password_field_shows() -> None:
    assert image_must_be_refused([El("push button"), El("password text")])
    assert image_must_be_refused([El("entry", attributes={"text-input-type": "password"})])
    assert not image_must_be_refused([El("password text", showing=False), El("entry")])
    assert not image_must_be_refused([])
    assert VaultSecretFilter().image_must_be_refused([El("password text")])
