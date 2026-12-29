"""Fix names in the transcription with the names Jarvis knows (plan 2108, product 610-611).

Apps, people and projects from memory replace words that sound like them: "plano"
becomes "Plane". Words are compared by sound (``phonetic``) without their final vowel,
since that is where Parakeet's Portuguese and the English name differ most. The
threshold is a starting value: calibration with the user's voice may move it.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from rapidfuzz import fuzz

from linux_jarvis.audio import phonetic

THRESHOLD = 90.0
MIN_LETTERS = 4


def _stem(text: str) -> str:
    return " ".join(re.sub(r"[aeiou]+$", "", w) or w for w in phonetic.key(text).split())


class NameCorrector:
    def __init__(self, names: Iterable[str] = (), *, threshold: float = THRESHOLD) -> None:
        self.threshold = threshold
        self._names: dict[str, str] = {}
        self.update(names)

    def update(self, names: Iterable[str]) -> None:
        self._names = {}
        for name in names:
            name = name.strip()
            if len(phonetic.plain(name).replace(" ", "")) >= MIN_LETTERS and len(name.split()) <= 3:
                self._names[_stem(name)] = name

    @property
    def names(self) -> list[str]:
        return sorted(self._names.values())

    def correct(self, text: str) -> str:
        """Replace one-, two- or three-word spans that sound like a known name."""
        if not self._names:
            return text
        tokens = re.findall(r"\w+|\W+", text)
        words = [i for i, tok in enumerate(tokens) if tok[0].isalnum()]
        out = list(tokens)
        used: set[int] = set()
        for size in (3, 2, 1):
            for j in range(len(words) - size + 1):
                span = words[j : j + size]
                if used.intersection(span):
                    continue
                phrase = "".join(tokens[span[0] : span[-1] + 1])
                if len(phonetic.plain(phrase).replace(" ", "")) < MIN_LETTERS:
                    continue
                name = self._best(phrase, size)
                if name is None:
                    continue
                out[span[0]] = name
                for k in range(span[0] + 1, span[-1] + 1):
                    out[k] = ""
                used.update(span)
        return "".join(out)

    def _best(self, phrase: str, size: int) -> str | None:
        stem = _stem(phrase)
        best, score = None, 0.0
        for name_stem, name in self._names.items():
            if len(name.split()) != size:
                continue
            s = fuzz.ratio(stem, name_stem)
            if s > score:
                best, score = name, s
        if best is None or score < self.threshold or best == phrase:
            return None
        return best
