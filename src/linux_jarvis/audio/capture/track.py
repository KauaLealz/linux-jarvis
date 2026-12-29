"""One recorded track: a ``parec`` process, cut at pauses into chunks of up to 20 s
(plan 2226-2234). Audio lives only in memory unless the user keeps it."""

from __future__ import annotations

import asyncio
import collections
import contextlib
import logging
import shutil
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol

import numpy as np

from linux_jarvis import brand, errors
from linux_jarvis.audio.capture import texts  # noqa: F401 - registers the strings
from linux_jarvis.i18n import t

log = logging.getLogger(__name__)

RATE = 16000
BLOCK = 512  # samples: 32 ms at 16 kHz, the same block the voice module uses
BLOCK_BYTES = BLOCK * 2
MAX_CHUNK_S = 20.0
PAUSE_S = 0.6
MIN_SPEECH_S = 0.3
PREROLL_BLOCKS = 6  # ~0.2 s kept before the first loud block
#: shortcut: fixed energy threshold instead of a voice detector; evolve to the voice
#: module's Silero VAD when it is exposed to capture (requests/voice.md).
SILENCE_DBFS = -45.0
_THRESHOLD = 32768.0 * 10 ** (SILENCE_DBFS / 20)

COMMON = (
    "--property=node.dont-reconnect=true",  # without it parec jumps to another sound when this one ends
    "--format=s16le",
    f"--rate={RATE}",
    "--channels=1",
    f"--client-name={brand.AUDIO_CLIENT_NAME}",
    "--raw",
)


def parec_stream(index: int) -> list[str]:
    """Record exactly one app stream (sink-input) and nothing else."""
    return ["parec", f"--monitor-stream={index}", *COMMON]


def parec_source(source: str) -> list[str]:
    """Record a microphone (the source the calling app records from)."""
    return ["parec", f"--device={source}", *COMMON]


def parec_missing() -> errors.JarvisError:
    return errors.JarvisError(t("capture.parec.what"), t("capture.parec.fix"), code="parec_missing")


@dataclass(frozen=True)
class Chunk:
    start: float  # wall clock of the first sample
    end: float
    pcm: bytes  # s16le mono 16 kHz


class Chunker:
    """Cuts a PCM stream at pauses; time comes from the sample count, not the clock."""

    def __init__(self, started_at: float) -> None:
        self.started_at = started_at
        self._pos = 0  # samples seen
        self._rest = b""
        self._buf = bytearray()
        self._chunk_start = 0
        self._voiced = 0
        self._silent = 0
        self._preroll: collections.deque[bytes] = collections.deque(maxlen=PREROLL_BLOCKS)
        self.last_voice: float | None = None

    @property
    def now(self) -> float:
        return self.started_at + self._pos / RATE

    def feed(self, data: bytes) -> list[Chunk]:
        out: list[Chunk] = []
        data = self._rest + data
        whole = len(data) - len(data) % BLOCK_BYTES
        self._rest = data[whole:]
        for i in range(0, whole, BLOCK_BYTES):
            block = data[i : i + BLOCK_BYTES]
            samples = np.frombuffer(block, dtype="<i2").astype(np.float32)
            loud = float(np.sqrt(np.mean(samples * samples))) >= _THRESHOLD
            if loud:
                self.last_voice = self.started_at + (self._pos + BLOCK) / RATE
            if not self._buf:
                if loud:
                    self._chunk_start = self._pos - len(self._preroll) * BLOCK
                    self._buf.extend(b"".join(self._preroll))
                    self._buf.extend(block)
                    self._voiced, self._silent = 1, 0
                else:
                    self._preroll.append(block)
            else:
                self._buf.extend(block)
                if loud:
                    self._voiced += 1
                    self._silent = 0
                else:
                    self._silent += 1
                if self._silent * BLOCK >= PAUSE_S * RATE or len(self._buf) >= MAX_CHUNK_S * RATE * 2:
                    out += self._emit()
            self._pos += BLOCK
        return out

    def skip(self, nbytes: int) -> list[Chunk]:
        """Time passes without audio (the track is muted): close the open chunk."""
        out = self._emit()
        self._pos += nbytes // 2
        self._preroll.clear()
        return out

    def flush(self) -> list[Chunk]:
        return self._emit()

    def _emit(self) -> list[Chunk]:
        buf, voiced = bytes(self._buf), self._voiced
        start = self._chunk_start
        self._buf.clear()
        self._voiced = self._silent = 0
        self._preroll.clear()
        if not buf or voiced * BLOCK < MIN_SPEECH_S * RATE:
            return []
        begin = self.started_at + start / RATE
        return [Chunk(begin, begin + len(buf) / 2 / RATE, buf)]


class Process(Protocol):
    """The part of asyncio.subprocess.Process a track uses (a fake in tests)."""

    async def read(self, n: int) -> bytes: ...
    def terminate(self) -> None: ...
    async def wait(self) -> int: ...


class _Subprocess:
    def __init__(self, proc: asyncio.subprocess.Process) -> None:
        self.proc = proc

    async def read(self, n: int) -> bytes:
        assert self.proc.stdout is not None
        return await self.proc.stdout.read(n)

    def terminate(self) -> None:
        with contextlib.suppress(ProcessLookupError):
            self.proc.terminate()

    async def wait(self) -> int:
        return await self.proc.wait()


async def spawn(argv: list[str]) -> Process:
    if shutil.which(argv[0]) is None:
        raise parec_missing()
    proc = await asyncio.create_subprocess_exec(
        *argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, stdin=asyncio.subprocess.DEVNULL
    )
    return _Subprocess(proc)


Spawner = Callable[[list[str]], Awaitable[Process]]


class Track:
    """Runs one parec and hands chunks to ``on_chunk``. ``you`` marks the user's mic."""

    def __init__(
        self,
        key: str,
        argv: list[str],
        *,
        started_at: float,
        on_chunk: Callable[[Track, Chunk], None],
        spawner: Spawner = spawn,
        keep_audio: bool = False,
        you: bool = False,
        app: str = "",
    ) -> None:
        self.key = key
        self.app = app
        self.argv = argv
        self.you = you
        self.chunker = Chunker(started_at)
        self.on_chunk = on_chunk
        self.spawner = spawner
        self.muted = False
        self.kept: bytearray | None = bytearray() if keep_audio else None
        self.error: errors.JarvisError | None = None
        self.got_data = False
        self.code: int | None = None
        self._proc: Process | None = None
        self._stopping = False

    @property
    def stopping(self) -> bool:
        return self._stopping

    async def run(self) -> None:
        try:
            self._proc = await self.spawner(self.argv)
        except errors.JarvisError as exc:
            self.error = exc
            return
        except OSError as exc:
            self.error = errors.JarvisError(t("capture.parec.what"), f"{exc}. {t('capture.parec.fix')}")
            return
        try:
            while data := await self._proc.read(BLOCK_BYTES * 8):
                self.got_data = True
                chunks = self.chunker.skip(len(data)) if self.muted else self.chunker.feed(data)
                if self.kept is not None and not self.muted:
                    self.kept.extend(data)
                for chunk in chunks:
                    self.on_chunk(self, chunk)
        finally:
            for chunk in self.chunker.flush():
                self.on_chunk(self, chunk)
            with contextlib.suppress(Exception):
                self.code = await asyncio.wait_for(self._proc.wait(), 2)
        if not self._stopping and not self.got_data:
            # parec ended before any sound and nobody stopped it: a stream error (not
            # linked yet, a bad index), not the end of the sound.
            self.error = errors.JarvisError(
                t("capture.track_failed.what", app=self.app, code=self.code if self.code is not None else "?"),
                t("capture.track_failed.fix"),
                code="track_failed",
            )

    def stop(self) -> None:
        if self._proc is not None and not self._stopping:
            self._stopping = True
            self._proc.terminate()
