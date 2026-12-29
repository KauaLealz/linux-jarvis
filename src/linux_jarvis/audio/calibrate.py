"""One-minute voice calibration (plan 2161-2162, product 608-609).

The first time the voice is turned on: Jarvis says a phrase to measure the echo of the
speaker on the microphone, then asks the user to call the name five times. The result
sets the barge-in gate (echo left over on the echo-cancelled source) and the lower
threshold of the wake word, and keeps the five calls as plan-B templates.

Hardware is reached only through ``CalibrationIO`` (the service wires the real mic and
speaker; tests pass recordings).
"""

from __future__ import annotations

import json
import time
import wave
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Protocol

import numpy as np

from linux_jarvis.audio import wake
from linux_jarvis.audio.bargein import rms
from linux_jarvis.audio.mic import RATE

CALLS = 5
CALL_SECONDS = 3.0
SILENCE_SECONDS = 1.0
CONFIRM_FLOOR = 0.2  # never accept a name call below this score
CONFIRM_FACTOR = 0.8


class CalibrationIO(Protocol):
    def say_and_record(self, text: str) -> tuple[np.ndarray, np.ndarray | None]:
        """Speak ``text`` and return (raw, echo-cancelled) recorded meanwhile."""
        ...

    def record(self, seconds: float) -> tuple[np.ndarray, np.ndarray | None]: ...

    def prompt(self, text: str) -> None:
        """Say or show an instruction (no recording)."""
        ...


class Scorer(Protocol):
    def __call__(self, audio: np.ndarray, /) -> float: ...


@dataclass
class Result:
    noise_rms: float
    echo_raw_rms: float  # what the plain mic hears of Jarvis
    echo_aec_rms: float  # what is left on the echo-cancelled source (the barge-in gate base)
    call_scores: list[float] = field(default_factory=list)
    confirm_threshold: float = wake.CONFIRM
    answer_threshold: float = wake.ANSWER
    at: float = field(default_factory=time.time)
    warnings: list[str] = field(default_factory=list)

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(asdict(self), indent=2))

    @classmethod
    def load(cls, path: Path) -> Result | None:
        try:
            return cls(**json.loads(path.read_text()))
        except (OSError, ValueError, TypeError):
            return None


def _write_wav(path: Path, audio: np.ndarray) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes((np.clip(audio, -1, 1) * 32767).astype("<i2").tobytes())


def run(io: CalibrationIO, score: Scorer, *, texts: dict[str, str], templates_dir: Path | None = None) -> Result:
    """The whole flow. ``texts``: "echo" (phrase to speak), "call" (ask for the name),
    "done". ``score(audio)`` is the wake-word max score over one recording."""
    noise_raw, _ = io.record(SILENCE_SECONDS)
    raw, aec = io.say_and_record(texts["echo"])
    result = Result(noise_rms=rms(noise_raw), echo_raw_rms=rms(raw), echo_aec_rms=rms(aec if aec is not None else raw))
    if aec is None:
        result.warnings.append("no_aec")
    for i in range(CALLS):
        io.prompt(texts["call"])
        call, _ = io.record(CALL_SECONDS)
        result.call_scores.append(round(float(score(call)), 3))
        if templates_dir is not None:
            _write_wav(templates_dir / f"call-{i + 1}.wav", call)
    if result.call_scores:
        lowest = min(result.call_scores)
        if lowest < wake.CONFIRM:
            result.confirm_threshold = round(max(CONFIRM_FLOOR, lowest * CONFIRM_FACTOR), 3)
        if lowest < CONFIRM_FLOOR:
            result.warnings.append("weak_calls")
    io.prompt(texts["done"])
    return result
