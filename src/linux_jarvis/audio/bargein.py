"""Talking over Jarvis (V5): any voice pauses the speech before it is understood.

Plan 2147-2162 and 3411-3430. Echo cancelling alone is not enough (no "para" said over
his voice was understood with it), so the echo-cancelled source is only the trigger:

1. a voice on the echo-cancelled source, louder than the echo left over, pauses the
   speech and the next task step (target: within 0.5 s; research 0.15-0.38 s);
2. the phrase is cut on that source and transcribed from the clean raw audio;
3. "para", "cancela" or a short voice nobody understood end the task; "continua"
   resumes; a phrase that was understood becomes the next request;
4. a noise without a voice resumes the speech after 1 s.

The energy gate depends on the speaker's echo, which calibration measures (``echo_rms``).
Without an echo-cancelled source the raw mic hears Jarvis at the user's level, so the
pipeline listens for barge-in there only with a gate calibrated on the raw echo (in
practice: a headset); otherwise it does not listen at all (Jarvis would pause himself).
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from enum import StrEnum

import numpy as np

from linux_jarvis.audio.commands import Do, match
from linux_jarvis.audio.mic import BLOCK, RATE

RESUME_AFTER_NOISE = 1.0
GATE_FLOOR = 0.006  # RMS; below this nothing counts as a voice
ECHO_MARGIN = 3.0  # a voice must be this many times the echo left over
UNCLEAR_SECONDS = 1.5


def rms(block: np.ndarray) -> float:
    return float(np.sqrt(np.mean(np.square(block, dtype=np.float64)))) if len(block) else 0.0


@dataclass
class Gate:
    echo_rms: float = 0.0  # measured by calibration on the echo-cancelled source
    margin: float = ECHO_MARGIN
    floor: float = GATE_FLOOR

    @property
    def level(self) -> float:
        return max(self.floor, self.echo_rms * self.margin)


class BargeDetector:
    """Feed echo-cancelled blocks while Jarvis speaks; ``feed`` returns True on a voice."""

    def __init__(self, speech: object, gate: Gate | None = None, *, window: float = 0.25) -> None:
        self.speech = speech  # SpeechDetector-like: feed(block) -> bool, reset()
        self.gate = gate or Gate()
        self._levels: deque[float] = deque(maxlen=max(1, int(window * RATE / BLOCK)))

    def feed(self, block: np.ndarray, *, gate: Gate | None = None) -> bool:
        """``gate`` overrides the echo-cancelled gate for this block (raw mic)."""
        voice = bool(self.speech.feed(block))  # type: ignore[attr-defined]
        self._levels.append(rms(block))
        return voice and float(np.mean(self._levels)) >= (gate or self.gate).level

    def reset(self) -> None:
        self.speech.reset()  # type: ignore[attr-defined]
        self._levels.clear()


class Outcome(StrEnum):
    CANCEL = "cancel"  # "para", "cancela", or a short voice not understood
    RESUME = "resume"  # "continua", or only a noise (after 1 s)
    REQUEST = "request"  # an understood phrase: the next request
    COMMAND = "command"  # another direct command (volume, pause music...)


def decide(text: str, seconds: float, *, question: bool = False) -> tuple[Outcome, object]:
    """What to do with what was said over Jarvis. When in doubt, he stops. ``question``: a
    question is open, so "sim"/"não" said over it answers it (a command)."""
    text = text.strip()
    if not text:
        return Outcome.RESUME, None
    m = match(text, single=True, question=question)
    if m is not None:
        if m.do is Do.STOP:
            return Outcome.CANCEL, m
        if m.do is Do.RESUME:
            return Outcome.RESUME, m
        return Outcome.COMMAND, m
    words = len(text.split())
    if seconds <= UNCLEAR_SECONDS or words <= 2:
        return Outcome.CANCEL, None
    return Outcome.REQUEST, text
