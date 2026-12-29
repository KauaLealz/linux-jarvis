"""Compare words by how they sound, so a wrong spelling still matches (plan 2163).

``key("Abaixe o volume")`` and ``key("abaixa o volume")`` come out close; so do
"Djárvis", "Jarvis" and "Jarves". Rules cover Brazilian Portuguese and English spelling,
which is what Parakeet writes for this user. Distances use rapidfuzz.
"""

from __future__ import annotations

import re
import unicodedata

from rapidfuzz import fuzz

_RULES: tuple[tuple[str, str], ...] = (
    (r"ph", "f"),
    (r"ch|sh", "x"),
    (r"lh", "li"),
    (r"nh", "ni"),
    (r"qu([ei])", r"k\1"),
    (r"qu", "k"),
    (r"gu([ei])", r"g\1"),
    (r"c([eiy])", r"s\1"),
    (r"c", "k"),
    (r"g([ei])", r"j\1"),
    (r"dj|dg", "j"),
    (r"ss|sc([ei])", r"s\1"),
    (r"z", "s"),
    (r"w", "u"),
    (r"y", "i"),
    (r"th", "t"),
    (r"ou", "o"),
    (r"ei", "e"),
    (r"h", ""),
    (r"([a-z])\1+", r"\1"),
    (r"[eiu]\b", "e"),  # unstressed final vowels: abaixa / abaixe, volume / volumi
    (r"(?<=\w)[ao]\b", "a"),
)


def plain(text: str) -> str:
    """Lowercase, no accents, letters, digits and single spaces only."""
    norm = unicodedata.normalize("NFKD", text.lower().replace("ç", "s"))
    norm = "".join(ch for ch in norm if not unicodedata.combining(ch))
    return re.sub(r"[^a-z0-9]+", " ", norm).strip()


def key(text: str) -> str:
    out = []
    for word in plain(text).split():
        if word.isdigit():
            out.append(word)
            continue
        for pattern, repl in _RULES:
            word = re.sub(pattern, repl, word)
        out.append(word)
    return " ".join(out)


def similarity(a: str, b: str) -> float:
    """0-100: how alike two phrases sound."""
    return float(fuzz.ratio(key(a), key(b)))


def is_latin(text: str) -> bool:
    """False when Parakeet wrote the phrase in another script (Cyrillic for "pausa")."""
    letters = [ch for ch in text if ch.isalpha()]
    return all("LATIN" in unicodedata.name(ch, "") for ch in letters)
