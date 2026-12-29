"""Speech detection (Silero in sherpa-onnx) and the end of a sentence.

Plan 2098-2100: speech of 0.25 s or more; a pause of 0.4 s ends a command and 0.8 s a
long sentence. The pause adapts: up to 1.5 s of speech is a command (the same limit
where Parakeet mixes languages, plan 2136), longer is a sentence.

Silero runs with a 0.15 s minimum silence, so its "speech ended" flip is the moment the
transcription can already start (plan 2105: "starts with 0.15 s of silence and restarts
if you continue"). The 0.4 / 0.8 s decision is made here on top of that flip.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

import numpy as np

from linux_jarvis.audio.mic import BLOCK, RATE

MIN_SPEECH = 0.25
EARLY_SILENCE = 0.15
SHORT_PAUSE = 0.4
LONG_PAUSE = 0.8
COMMAND_SECONDS = 1.5
MAX_SPEECH = 20.0
#: Silero flips to "speech" about 0.31 s after the voice starts (0.25 s minimum + one
#: window); keep 0.3 s more before that so short commands keep their first syllable.
PRE_ROLL = 0.65


class SpeechDetector:
    """Silero VAD in 32 ms windows. ``feed(block)`` -> is speech going on now."""

    def __init__(self, model: Path, *, threshold: float = 0.5, min_silence: float = EARLY_SILENCE) -> None:
        import sherpa_onnx

        cfg = sherpa_onnx.VadModelConfig()
        cfg.silero_vad.model = str(model)
        cfg.silero_vad.threshold = threshold
        cfg.silero_vad.min_silence_duration = min_silence
        cfg.silero_vad.min_speech_duration = MIN_SPEECH
        cfg.silero_vad.window_size = BLOCK
        cfg.silero_vad.max_speech_duration = MAX_SPEECH
        cfg.sample_rate = RATE
        cfg.num_threads = 1
        self._vad = sherpa_onnx.VoiceActivityDetector(cfg, buffer_size_in_seconds=30)

    def feed(self, block: np.ndarray) -> bool:
        self._vad.accept_waveform(block)
        while not self._vad.empty():  # segments are cut from our own ring buffer instead
            self._vad.pop()
        return bool(self._vad.is_speech_detected())

    def reset(self) -> None:
        self._vad.reset()


class Kind(StrEnum):
    START = "start"  # someone started talking (sample = estimated start)
    EARLY = "early"  # 0.15 s of silence: start transcribing what we have
    RESUME = "resume"  # talking again before the end: drop the early transcription
    END = "end"  # the sentence ended (sample = end of the voice)


@dataclass(frozen=True)
class Mark:
    kind: Kind
    sample: int
    start: int  # start of the utterance this mark belongs to


class Endpointer:
    """Turns per-block speech flags into START / EARLY / RESUME / END marks."""

    def __init__(
        self,
        *,
        short_pause: float = SHORT_PAUSE,
        long_pause: float = LONG_PAUSE,
        command_seconds: float = COMMAND_SECONDS,
        max_speech: float = MAX_SPEECH,
    ) -> None:
        self.short_pause = int(short_pause * RATE)
        self.long_pause = int(long_pause * RATE)
        self.command = int(command_seconds * RATE)
        self.max = int(max_speech * RATE)
        self.start: int | None = None
        self.silence_from: int | None = None
        self._was_speech = False

    @property
    def active(self) -> bool:
        return self.start is not None

    def pause_needed(self) -> int:
        """Samples of silence that end the current utterance (adaptive)."""
        if self.start is None or self.silence_from is None:
            return self.short_pause
        voiced = self.silence_from - self.start - int(PRE_ROLL * RATE)
        return self.short_pause if voiced <= self.command else self.long_pause

    def update(self, speech: bool, now: int) -> list[Mark]:
        """``now``: absolute sample index at the end of the block just fed."""
        marks: list[Mark] = []
        if speech and not self._was_speech:
            if self.start is None:
                self.start = max(0, now - int(PRE_ROLL * RATE))
                marks.append(Mark(Kind.START, self.start, self.start))
            elif self.silence_from is not None:
                marks.append(Mark(Kind.RESUME, now, self.start))
            self.silence_from = None
        elif not speech and self._was_speech and self.start is not None:
            self.silence_from = max(self.start, now - int(EARLY_SILENCE * RATE))
            marks.append(Mark(Kind.EARLY, now, self.start))
        self._was_speech = speech
        if self.start is None:
            return marks
        if self.silence_from is not None and now - self.silence_from >= self.pause_needed():
            marks.append(self._end(self.silence_from))
        elif now - self.start >= self.max:
            marks.append(self._end(now))
        return marks

    def _end(self, sample: int) -> Mark:
        start = self.start or 0
        self.start = None
        self.silence_from = None
        return Mark(Kind.END, sample, start)

    def reset(self) -> None:
        self.start = None
        self.silence_from = None
        self._was_speech = False
