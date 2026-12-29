"""Speech to text: Parakeet v3 in sherpa-onnx, two threads (plan 2105-2107, 2136-2138).

* The transcription starts after 0.15 s of silence and starts again if the person keeps
  talking (``Speculator``), so most of it is done when the 0.4 s pause ends.
* Short phrases (up to 1.5 s) are where Parakeet picks the wrong language: "pausa" may
  come out in Russian. When such a phrase matches no command, it is transcribed again
  with a recorded Portuguese phrase in front (the research run proved it: "Teste de voz.
  Pausa.").
* Parakeet returns no language. ``language_of`` guesses pt or en from the words (V2).
"""

from __future__ import annotations

import logging
import re
import threading
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from linux_jarvis.audio import models, phonetic
from linux_jarvis.audio.mic import RATE, read_wav

log = logging.getLogger(__name__)

THREADS = 2
SHORT_SECONDS = 1.5
PREFIX_GAP = 0.2


class Transcriber:
    """Parakeet TDT 0.6b v3 (int8). Loading takes about 2 s warm and 650 MB."""

    def __init__(self, model_dir: Path, *, threads: int = THREADS) -> None:
        import sherpa_onnx

        d = model_dir
        self._rec = sherpa_onnx.OfflineRecognizer.from_transducer(
            encoder=str(d / "encoder.int8.onnx"),
            decoder=str(d / "decoder.int8.onnx"),
            joiner=str(d / "joiner.int8.onnx"),
            tokens=str(d / "tokens.txt"),
            model_type="nemo_transducer",
            num_threads=threads,
            decoding_method="greedy_search",
        )
        self._lock = threading.Lock()  # one decode at a time keeps the thread budget

    def __call__(self, audio: np.ndarray) -> str:
        with self._lock:
            stream = self._rec.create_stream()
            stream.accept_waveform(RATE, np.ascontiguousarray(audio, np.float32))
            self._rec.decode_stream(stream)
            return str(stream.result.text).strip()


Transcribe = Callable[[np.ndarray], str]


def load_prefix() -> np.ndarray:
    return read_wav(models.PREFIX_WAV)


def strip_prefix(text: str, prefix_text: str = models.PREFIX_TEXT) -> str:
    """Remove the prefix phrase's words from the front of ``text``."""
    words = text.split()
    want = phonetic.plain(prefix_text).split()
    i = 0
    for w in want:
        if i < len(words) and phonetic.similarity(words[i], w) >= 70:
            i += 1
    return " ".join(words[i:]).lstrip(" .,!?;:")


def with_prefix(transcribe: Transcribe, audio: np.ndarray, prefix: np.ndarray) -> str:
    gap = np.zeros(int(PREFIX_GAP * RATE), np.float32)
    return strip_prefix(transcribe(np.concatenate([prefix, gap, audio])))


def is_short(audio: np.ndarray) -> bool:
    return len(audio) / RATE <= SHORT_SECONDS + 0.65  # the cut keeps 0.65 s of pre-roll


@dataclass
class _Job:
    key: tuple[int, int]
    future: Future[str]


class Speculator:
    """Transcribes in the background while the pause is still running."""

    def __init__(self, transcribe: Transcribe) -> None:
        self.transcribe = transcribe
        self._pool = ThreadPoolExecutor(1, thread_name_prefix="stt")
        self._job: _Job | None = None

    def start(self, start: int, end: int, audio: np.ndarray) -> None:
        self.drop()  # an older guess still waiting would only delay this one
        self._job = _Job((start, end), self._pool.submit(self.transcribe, audio))

    def drop(self) -> None:
        """Forget the early decode; cancel it if it has not started (one running decode
        finishes, since sherpa-onnx cannot be interrupted)."""
        job, self._job = self._job, None
        if job is not None:
            job.future.cancel()

    def result(self, start: int, end: int, audio: np.ndarray, *, slack: int = int(0.2 * RATE)) -> str:
        """The early result when it covered the same audio (within ``slack``), else a new decode."""
        job, self._job = self._job, None
        if job is not None and job.key[0] == start and abs(job.key[1] - end) <= slack:
            return job.future.result()
        return self.transcribe(audio)

    def close(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)


_PT = set(
    [
        "a",
        "o",
        "os",
        "as",
        "de",
        "da",
        "do",
        "das",
        "dos",
        "que",
        "e",
        "é",
        "em",
        "um",
        "uma",
        "para",
        "pra",
        "por",
        "com",
        "não",
        "nao",
        "abre",
        "abrir",
        "fecha",
        "manda",
        "me",
        "meu",
        "minha",
        "você",
        "voce",
        "isso",
        "esse",
        "essa",
        "está",
        "esta",
        "tá",
        "ta",
        "qual",
        "quais",
        "quando",
        "onde",
        "como",
        "hoje",
        "amanhã",
        "agora",
        "tudo",
        "volume",
        "música",
        "musica",
        "tela",
        "pausa",
        "próxima",
        "proxima",
        "abaixa",
        "aumenta",
        "trava",
        "fica",
        "olha",
        "escreve",
        "lista",
        "compras",
        "ele",
        "ela",
        "na",
        "no",
        "nas",
        "nos",
        "ao",
        "aos",
        "já",
        "ja",
        "mais",
        "muito",
        "obrigado",
        "favor",
    ]
)
_EN = set(
    [
        "the",
        "a",
        "an",
        "to",
        "of",
        "and",
        "is",
        "are",
        "what",
        "what's",
        "whats",
        "how",
        "when",
        "where",
        "who",
        "open",
        "close",
        "send",
        "me",
        "my",
        "you",
        "your",
        "it",
        "this",
        "that",
        "please",
        "can",
        "could",
        "would",
        "on",
        "in",
        "at",
        "for",
        "with",
        "from",
        "time",
        "day",
        "today",
        "tomorrow",
        "now",
        "stop",
        "pause",
        "next",
        "music",
        "screen",
        "lock",
        "volume",
        "turn",
        "up",
        "down",
        "hey",
        "write",
        "list",
    ]
)


def language_of(text: str, default: str = "pt") -> str:
    """'pt' or 'en' from the words. Accents count as Portuguese."""
    if re.search(r"[ãõçáéíóúâêô]", text.lower()):
        return "pt"
    words = phonetic.plain(text).split()
    pt = sum(w in _PT for w in words)
    en = sum(w in _EN for w in words)
    if pt == en:
        return default
    return "pt" if pt > en else "en"
