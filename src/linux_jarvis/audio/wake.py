"""Hearing the name: livekit-wakeword, confirmed by the transcription when unsure (V1).

Plan 2102-2104, 2205-2215 and 3355-3366:

* above 0.95 the detector answers; between 0.5 and 0.95 the transcription of what
  follows must contain the name ("Jarvis", "Djárvis", "Hey Jarvis") to answer;
* models: the pretrained English ``hey_jarvis.onnx`` plus the Portuguese ``jarvis_pt.onnx``
  trained once on Colab (scripts/train_wakeword.md), used when present;
* plan B: a detector built from 10 recordings of the user's own "Jarvis"
  (``TemplateDetector``), also confirmed by the transcription (16 of 18 in the research).

Calibration can move both thresholds (synthetic voices score far lower than real ones).
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

import numpy as np

from linux_jarvis.audio import phonetic
from linux_jarvis.audio.mic import RATE, read_wav

ANSWER = 0.95
CONFIRM = 0.5

NAME_FORMS = ("jarvis", "djarvis", "jarves", "jervis", "jarbas", "harvis", "charvis", "jarvi")
_NAME_KEYS = {phonetic.key(n) for n in NAME_FORMS}


class Verdict(StrEnum):
    NO = "no"
    ANSWER = "answer"  # sure: answer now
    CONFIRM = "confirm"  # maybe: answer only if the transcription has the name


def verdict(score: float, *, answer: float = ANSWER, confirm: float = CONFIRM) -> Verdict:
    if score >= answer:
        return Verdict.ANSWER
    if score >= confirm:
        return Verdict.CONFIRM
    return Verdict.NO


def has_name(text: str, *, threshold: float = 80.0) -> bool:
    """True when a word of ``text`` sounds like the name (confirms a 0.5-0.95 score)."""
    from rapidfuzz import fuzz

    for word in phonetic.plain(text).split()[:4]:  # the name opens the request
        k = phonetic.key(word)
        if any(fuzz.ratio(k, n) >= threshold for n in _NAME_KEYS):
            return True
    return False


def strip_name(text: str) -> str:
    """Drop the leading "Hey Jarvis," so the request starts at its first real word."""
    words = re.findall(r"\S+", text)
    for i, word in enumerate(words[:4]):
        if has_name(word):
            return " ".join(words[i + 1 :]).lstrip(" ,.!?:;")
    return text


class WakeModels:
    """livekit-wakeword over the pretrained and (when present) the Portuguese model."""

    def __init__(self, paths: Sequence[Path]) -> None:
        from livekit.wakeword import WakeWordModel
        from onnxruntime import SessionOptions  # type: ignore[attr-defined]

        self.paths = [p for p in paths if p.exists()]
        if not self.paths:
            raise FileNotFoundError("no wake word model")
        # One thread, no spinning: with ONNX Runtime's defaults the pool spins between the
        # 80 ms steps and held 9 cores at 100% in the daemon (measured with top -H).
        opts = SessionOptions()
        opts.intra_op_num_threads = 1
        opts.inter_op_num_threads = 1
        opts.add_session_config_entry("session.intra_op.allow_spinning", "0")
        opts.add_session_config_entry("session.inter_op.allow_spinning", "0")
        self._model = WakeWordModel(models=[str(p) for p in self.paths], sess_options=opts)

    def score(self, block: np.ndarray) -> float:
        scores = self._model.predict(block)
        return float(max(scores.values(), default=0.0))

    def reset(self) -> None:
        self._model.reset()


# --------------------------------------------------------------------------- plan B


def features(audio: np.ndarray, *, n_fft: int = 512, hop: int = 160, bands: int = 24) -> np.ndarray:
    """Log energies in mel-spaced bands, mean-normalized (frames x bands)."""
    if len(audio) < n_fft:
        audio = np.pad(audio, (0, n_fft - len(audio)))
    window = np.hanning(n_fft).astype(np.float32)
    frames = np.lib.stride_tricks.sliding_window_view(audio, n_fft)[::hop] * window
    power = np.abs(np.fft.rfft(frames, axis=1)) ** 2
    mel = lambda f: 2595 * np.log10(1 + f / 700)  # noqa: E731
    edges = np.interp(
        np.linspace(mel(80), mel(7600), bands + 2),
        mel(np.linspace(0, RATE / 2, power.shape[1])),
        np.arange(power.shape[1]),
    )
    fb = np.zeros((bands, power.shape[1]), np.float32)
    for b in range(bands):
        lo, mid, hi = edges[b], edges[b + 1], edges[b + 2]
        idx = np.arange(power.shape[1])
        fb[b] = np.clip(np.minimum((idx - lo) / max(mid - lo, 1e-6), (hi - idx) / max(hi - mid, 1e-6)), 0, None)
    feats = np.log(power @ fb.T + 1e-8)
    return feats - feats.mean(axis=0)


def dtw(a: np.ndarray, b: np.ndarray) -> float:
    """Length-normalized dynamic time warping distance between two feature sequences."""
    cost = np.sqrt(((a[:, None, :] - b[None, :, :]) ** 2).sum(-1))
    n, m = cost.shape
    acc = np.full((n + 1, m + 1), np.inf)
    acc[0, 0] = 0.0
    for i in range(1, n + 1):
        row = cost[i - 1]
        for j in range(1, m + 1):
            acc[i, j] = row[j - 1] + min(acc[i - 1, j], acc[i, j - 1], acc[i - 1, j - 1])
    return float(acc[n, m] / (n + m))


def trim(audio: np.ndarray, level: float = 0.02) -> np.ndarray:
    idx = np.flatnonzero(np.abs(audio) > level)
    return audio[idx[0] : idx[-1] + 1] if len(idx) else audio


@dataclass
class TemplateDetector:
    """Plan B: 10 recordings of the user's "Jarvis". ``score`` is 0-1 (1 = same as a template).

    ``scale`` is the typical distance between the user's own recordings (leave-one-out,
    set by ``fit``): that distance scores 0.95, and the score falls with the cube of the
    distance, so a different sound (three times as far) lands near 0.
    """

    templates: list[np.ndarray]
    scale: float = 1.0

    @classmethod
    def from_dir(cls, folder: Path) -> TemplateDetector:
        clips = [trim(read_wav(p)) for p in sorted(folder.glob("*.wav"))]
        if len(clips) < 3:
            raise FileNotFoundError(f"{folder}: need the user's recordings (10)")
        det = cls([features(c) for c in clips])
        det.fit()
        return det

    def fit(self) -> None:
        if len(self.templates) < 2:
            return
        dists = [min(dtw(t, o) for j, o in enumerate(self.templates) if j != i) for i, t in enumerate(self.templates)]
        typical = float(np.median(dists)) or 1.0
        self.scale = typical

    def score(self, audio: np.ndarray) -> float:
        """Score one candidate segment (the start of an utterance, about 1 s)."""
        f = features(trim(audio))
        best = min(dtw(f, t) for t in self.templates)
        return float(0.95 ** ((best / self.scale) ** 3))
