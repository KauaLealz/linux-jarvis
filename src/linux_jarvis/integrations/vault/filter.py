"""The secret filter (S3, plan 1007-1036, 1966, 2593-2596).

Every text that leaves Jarvis (to Claude, to memory, to the log, to the screen) goes
through ``SecretFilter.redact``. It removes:

* vault passwords: every login password of the vault, read once the vault is seen
  unlocked (``RbwVault.learn_vault``), and each one used, generated or saved later. The
  filter never keeps a password: it keeps a keyed BLAKE2b digest per password, with a
  key made at start, and compares digests of text windows in constant time;
* generic secrets: private key blocks, JWTs, API keys with known prefixes, bearer
  tokens, ``password=...`` style assignments, passwords in URLs, verification codes,
  card numbers (Luhn), CPF and CNPJ (check digits).

``image_must_be_refused`` says whether a window image must not be sent because a
password field is on screen.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import threading
from collections.abc import Callable, Iterable, Mapping
from typing import Protocol

#: Shorter vault secrets are not looked for: they would match ordinary words.
MIN_KNOWN_LENGTH = 4

_ASCII_SPACE = frozenset(b" \t\n\r\x0b\x0c")


def _marker(kind: str) -> str:
    return f"[redacted:{kind}]"


# ---------------------------------------------------------------- known secrets


class KnownSecrets:
    """Digests of the vault secrets known in this run. Thread-safe."""

    def __init__(self) -> None:
        self._key = os.urandom(32)
        # character length -> [(digest, spans_whitespace_or_non_ascii)]
        self._by_len: dict[int, list[tuple[bytes, bool]]] = {}
        self._lock = threading.Lock()

    def _digest(self, data: bytes | bytearray | memoryview) -> bytes:
        return hashlib.blake2b(data, key=self._key, digest_size=32).digest()

    def add(self, secret: bytes | bytearray | memoryview) -> None:
        """Learn a secret (UTF-8 bytes). The bytes are read in place, never copied."""
        view = memoryview(secret)
        chars = sum(1 for b in view if b & 0xC0 != 0x80)
        if chars < MIN_KNOWN_LENGTH:
            return
        loose = any(b in _ASCII_SPACE or b >= 0x80 for b in view)
        digest = self._digest(view)
        with self._lock:
            entries = self._by_len.setdefault(chars, [])
            if not any(hmac.compare_digest(digest, d) for d, _ in entries):
                entries.append((digest, loose))

    def __len__(self) -> int:
        with self._lock:
            return sum(len(v) for v in self._by_len.values())

    def clear(self) -> None:
        with self._lock:
            self._by_len.clear()

    def spans(self, text: str) -> list[tuple[int, int]]:
        """Where known secrets appear in ``text``, as (start, end) character spans."""
        with self._lock:
            groups = {n: list(v) for n, v in self._by_len.items()}
        found: list[tuple[int, int]] = []
        for length, entries in groups.items():
            digests = [d for d, _ in entries]
            if any(loose for _, loose in entries):
                regions = [(0, len(text))]  # the secret may hold spaces: slide over everything
            else:
                regions = [(m.start(), m.end()) for m in re.finditer(r"\S+", text) if m.end() - m.start() >= length]
            for start, end in regions:
                i = start
                while i + length <= end:
                    window = text[i : i + length].encode("utf-8", "surrogatepass")
                    d = self._digest(window)
                    hit = False
                    for known in digests:  # compare with every digest: no early exit on a match
                        hit |= hmac.compare_digest(d, known)
                    if hit:
                        found.append((i, i + length))
                        i += length
                    else:
                        i += 1
        return found


# ---------------------------------------------------------------- generic patterns


def luhn_ok(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        n = ord(ch) - 48
        if i % 2:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


def cpf_ok(digits: str) -> bool:
    if len(digits) != 11 or len(set(digits)) == 1:
        return False
    nums = [int(c) for c in digits]
    for size in (9, 10):
        s = sum(n * w for n, w in zip(nums[:size], range(size + 1, 1, -1), strict=True))
        check = (s * 10) % 11 % 10
        if check != nums[size]:
            return False
    return True


def cnpj_ok(digits: str) -> bool:
    if len(digits) != 14 or len(set(digits)) == 1:
        return False
    nums = [int(c) for c in digits]
    weights = (6, 5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2)
    for size in (12, 13):
        s = sum(n * w for n, w in zip(nums[:size], weights[13 - size :], strict=True))
        check = 0 if s % 11 < 2 else 11 - s % 11
        if check != nums[size]:
            return False
    return True


def _only_digits(s: str) -> str:
    return "".join(c for c in s if c.isdigit())


# (kind, pattern, group to redact (0 = whole match), validator of the redacted text)
_Rule = tuple[str, re.Pattern[str], int, Callable[[str], bool] | None]

_PREFIXED_KEYS = "|".join(
    (
        r"sk-ant-[A-Za-z0-9_\-]{20,}",  # Anthropic
        r"sk-(?:proj-|svcacct-)?[A-Za-z0-9_\-]{20,}",  # OpenAI
        r"gh[pousr]_[A-Za-z0-9]{30,}",  # GitHub tokens
        r"github_pat_[A-Za-z0-9_]{22,}",
        r"glpat-[A-Za-z0-9_\-]{20,}",  # GitLab
        r"(?:AKIA|ASIA)[0-9A-Z]{16}",  # AWS access key id
        r"AIza[0-9A-Za-z_\-]{35}",  # Google API key
        r"ya29\.[0-9A-Za-z_\-]{20,}",  # Google OAuth access token
        r"xox[abprs]-[A-Za-z0-9\-]{10,}",  # Slack
        r"(?:sk|rk|pk)_(?:live|test)_[A-Za-z0-9]{16,}",  # Stripe
        r"whsec_[A-Za-z0-9]{20,}",
        r"npm_[A-Za-z0-9]{36}",
        r"pypi-[A-Za-z0-9_\-]{50,}",
        r"hf_[A-Za-z0-9]{30,}",  # Hugging Face
        r"SG\.[A-Za-z0-9_\-]{16,}\.[A-Za-z0-9_\-]{16,}",  # SendGrid
    )
)

_RULES: tuple[_Rule, ...] = (
    (
        "private key",
        re.compile(
            r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----"
            r"(?:.*?-----END (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----|.*\Z)",
            re.S,
        ),
        0,
        None,
    ),
    ("api key", re.compile(rf"(?<![A-Za-z0-9_\-])(?:{_PREFIXED_KEYS})"), 0, None),
    ("token", re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}\.eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]*"), 0, None),
    ("token", re.compile(r"(?i)\bbearer\s+([A-Za-z0-9._~+/\-]{16,}=*)"), 1, None),
    ("password", re.compile(r"(?i)\b[a-z][a-z0-9+.\-]*://[^\s:/@]+:([^\s@/]+)@"), 1, None),
    (
        "password",
        re.compile(
            r"(?i)(?<![a-z])(?:password|passwd|pwd|senha|passphrase|secret|client[_\-]?secret|api[_\-]?key|"
            r"access[_\-]?token|auth[_\-]?token|refresh[_\-]?token|token)(?![a-z])[\"']?\s*[:=]\s*"
            r"(\"[^\"\n]{4,}\"|'[^'\n]{4,}'|[^\s,;]{4,})"
        ),
        1,
        None,
    ),
    (
        "code",
        re.compile(
            r"(?i)\b(?:code|c[óo]digo|otp|pin|verification|verifica[çc][ãa]o|2fa|one[\- ]time)\b"
            r"[^\d\n]{0,30}?(?<![\d.,])(\d{4,8})(?![\d.,]\d)"
        ),
        1,
        lambda s: not (len(s) == 4 and 1900 <= int(s) <= 2099),  # "code from 2026" is a year
    ),
    ("code", re.compile(r"\bG-\d{6}\b"), 0, None),
    ("cnpj", re.compile(r"(?<![\d.])\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2}(?![\d])"), 0, lambda s: cnpj_ok(_only_digits(s))),
    ("cpf", re.compile(r"(?<![\d.])\d{3}\.\d{3}\.\d{3}-\d{2}(?![\d])"), 0, lambda s: cpf_ok(_only_digits(s))),
    (
        "card",
        # Groups of 3+ digits (the last may be shorter): an ISO date's "-12-29" never
        # starts or joins a card, so "2026-11-29 2026-12-02" is not one.
        re.compile(r"(?<![\d\-])\d{3,}(?:[ \-]\d{3,})*(?:[ \-]\d{1,2})?(?![\d\-])"),
        0,
        lambda s: 13 <= len(_only_digits(s)) <= 19 and luhn_ok(_only_digits(s)),
    ),
    ("cnpj", re.compile(r"(?<!\d)\d{14}(?!\d)"), 0, cnpj_ok),
    ("cpf", re.compile(r"(?<!\d)\d{11}(?!\d)"), 0, cpf_ok),
)


def _pattern_spans(text: str) -> list[tuple[int, int, str]]:
    spans: list[tuple[int, int, str]] = []
    for kind, pattern, group, valid in _RULES:
        for m in pattern.finditer(text):
            start, end = m.span(group)
            if start < 0 or (valid is not None and not valid(m.group(group))):
                continue
            spans.append((start, end, kind))
    return spans


def _apply(text: str, spans: Iterable[tuple[int, int, str]]) -> str:
    ordered = sorted(spans, key=lambda s: (s[0], -s[1]))
    out: list[str] = []
    pos = 0
    for start, end, kind in ordered:
        if end <= pos:
            continue  # inside an earlier span
        start = max(start, pos)
        out.append(text[pos:start])
        out.append(_marker(kind))
        pos = end
    out.append(text[pos:])
    return "".join(out)


class VaultSecretFilter:
    """``SecretFilter`` implementation (slot ``secrets``)."""

    def __init__(self, known: KnownSecrets | None = None) -> None:
        self.known = known or KnownSecrets()

    def learn(self, secret: bytes | bytearray | memoryview) -> None:
        """Remember a vault secret for this session (only its keyed digest is kept)."""
        self.known.add(secret)

    def redact(self, text: str) -> str:
        if not text:
            return text
        spans = [(s, e, "password") for s, e in self.known.spans(text)]
        spans += _pattern_spans(text)
        return _apply(text, spans) if spans else text

    def image_must_be_refused(self, elements: Iterable[ElementInfo]) -> bool:
        return image_must_be_refused(elements)


# ---------------------------------------------------------------- images


class ElementInfo(Protocol):
    """What the image check needs to know about one accessible element of the window.

    ``role``: the Atspi role name (``Atspi.Accessible.get_role_name()``), e.g. "password text".
    ``showing``: the element has the SHOWING state.
    ``attributes``: Atspi object attributes (``get_attributes()``); browsers expose
    ``text-input-type`` ("password") and the DOM ``type``/``id`` there.
    """

    @property
    def role(self) -> str: ...

    @property
    def showing(self) -> bool: ...

    @property
    def attributes(self) -> Mapping[str, str]: ...


_PASSWORD_ROLES = frozenset({"password text", "password_text", "password-text"})
_PASSWORD_ATTRS = ("text-input-type", "input-type", "type")


def is_password_field(element: ElementInfo) -> bool:
    if element.role.strip().lower() in _PASSWORD_ROLES:
        return True
    attrs = element.attributes
    return any(attrs.get(key, "").strip().lower() == "password" for key in _PASSWORD_ATTRS)


def image_must_be_refused(elements: Iterable[ElementInfo]) -> bool:
    """True when any password field is showing in the window: no image may be sent
    (plan 1029-1031, 2594). The caller passes the visible elements it already walked."""
    return any(e.showing and is_password_field(e) for e in elements)
