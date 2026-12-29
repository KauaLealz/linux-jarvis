"""The filter that runs before anything is written to memory (plan 950, 2418).

Passwords, codes, card numbers and Brazilian document numbers (CPF, CNPJ, RG, CNH...)
are refused with an explanation, never stored. This is our own pattern filter; the
service also runs the vault's ``SecretFilter`` (it knows the real vault passwords).

``secret_kind(text)`` returns the i18n key of what was found, or None.
Owner: memory (K07).
"""

from __future__ import annotations

import re

_PASSWORD = re.compile(
    r"\b(senhas?|password|passwd|passphrase|pwd|pin|passcode|palavra[- ]passe)\b"
    r"[^\n]{0,30}?(?:\s(?:é|eh|is|was|era|vale|equals)\s|[:=])\s*\S{3,}",
    re.IGNORECASE,
)
#: The keyword right before one token with a digit or an inner symbol ("senha hunter22").
_PASSWORD_BARE = re.compile(
    r"\b(senhas?|password|passwd|passphrase|pwd|passcode|palavra[- ]passe)\s+(?=\S*\d|\S*\w[^\w\s]\w)\S{4,}",
    re.IGNORECASE,
)
_CODE = re.compile(
    r"\b(c[óo]digo|code|otp|2fa|token|pin|verifica[çc][ãa]o|verification|recupera[çc][ãa]o|recovery|backup)\b"
    r"[^\n/]{0,25}?(?<![\w-])\d{4,8}(?![\w-])",
    re.IGNORECASE,
)
#: Access keys and tokens with a known shape, or long random-looking strings.
_KEY = re.compile(
    r"\b(?:sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|xox[abpr]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16}"
    r"|AIza[0-9A-Za-z_-]{30,}|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,})"
)
_RANDOM = re.compile(r"\b(?=[A-Za-z0-9]*\d)(?=[A-Za-z0-9]*[A-Za-z])[A-Za-z0-9]{24,}\b")
_CARD = re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)")
_CPF_FMT = re.compile(r"(?<!\d)\d{3}\.\d{3}\.\d{3}-\d{2}(?!\d)")
_CNPJ_FMT = re.compile(r"(?<!\d)\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2}(?!\d)")
_DIGITS_11_14 = re.compile(r"(?<![\d.])(\d{11}|\d{14})(?![\d.])")
_RG_FMT = re.compile(r"(?<!\d)\d{1,2}\.\d{3}\.\d{3}-[\dxX](?![\d])")
_DOC_WORD = re.compile(
    r"\b(cpf|cnpj|rg|identidade|registro geral|cnh|passaporte|passport|t[íi]tulo de eleitor|pis|nis|pasep"
    r"|ssn|social security|renavam)\b[^\n]{0,20}?\d[\d.\-/ xX]{4,}",
    re.IGNORECASE,
)


def _luhn(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
    return total % 10 == 0


def cpf_valid(digits: str) -> bool:
    if len(digits) != 11 or digits == digits[0] * 11:
        return False
    for size in (9, 10):
        total = sum(int(digits[i]) * (size + 1 - i) for i in range(size))
        check = (total * 10) % 11 % 10
        if check != int(digits[size]):
            return False
    return True


def cnpj_valid(digits: str) -> bool:
    if len(digits) != 14 or digits == digits[0] * 14:
        return False
    for size in (12, 13):
        weights = [5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2] if size == 12 else [6, 5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2]
        total = sum(int(digits[i]) * weights[i] for i in range(size))
        check = 0 if total % 11 < 2 else 11 - total % 11
        if check != int(digits[size]):
            return False
    return True


def secret_kind(text: str) -> str | None:
    """i18n key of the secret found in ``text`` ("memory.secret.card"...), or None."""
    if _PASSWORD.search(text) or _PASSWORD_BARE.search(text):
        return "memory.secret.password"
    if _CODE.search(text) or _KEY.search(text) or _RANDOM.search(text):
        return "memory.secret.code"
    if _CPF_FMT.search(text) or _CNPJ_FMT.search(text) or _RG_FMT.search(text) or _DOC_WORD.search(text):
        return "memory.secret.document"
    for m in _DIGITS_11_14.finditer(text):
        if cpf_valid(m.group(1)) or cnpj_valid(m.group(1)):
            return "memory.secret.document"
    for m in _CARD.finditer(text):
        digits = re.sub(r"\D", "", m.group(0))
        if 13 <= len(digits) <= 19 and _luhn(digits):
            return "memory.secret.card"
    return None
