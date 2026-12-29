"""Contract of app-audio capture for the ``listen`` tool (K20, K21).

Registered by the capture subsystem with ``ctx.backends.register("capture", impl)``.
Voice talks through events (``Say``, ``StopRequested``, ``MuteRequested``,
``TalkRequested``) on the bus; its only backend is speech-to-text for capture chunks
(``Transcriber``, slot ``stt``). Plan: lines 726-805 and 2220-2249.

Owner of this file: foundation (K02). Shared contract.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Protocol, runtime_checkable

from linux_jarvis import errors

ListenAction = Literal["start", "stop", "read"]


@dataclass(frozen=True)
class TranscriptLine:
    at: float
    text: str
    speaker: str | None = None  # None: no name (never guessed); "you" for the user's mic


@dataclass(frozen=True)
class ListenState:
    active: bool
    app: str | None = None
    capture_id: int | None = None
    lines: tuple[TranscriptLine, ...] = ()
    note: str = ""  # "Chrome mixes all tabs: Firefox is better for meetings"


@runtime_checkable
class CaptureBackend(Protocol):
    async def resolve_app(self, app: str | None) -> str | None:
        """Desktop-file id of the app to listen to (None = the one playing sound now)."""
        ...

    async def start(self, app: str) -> ListenState: ...

    async def stop(self, app: str | None) -> ListenState: ...

    async def read(self, app: str | None, *, last: int = 20) -> ListenState: ...


class NotBuiltCapture:
    def _nb(self) -> errors.JarvisError:
        return errors.not_built("feature.capture")

    async def resolve_app(self, app: str | None) -> str | None:
        raise self._nb()

    async def start(self, app: str) -> ListenState:
        raise self._nb()

    async def stop(self, app: str | None) -> ListenState:
        raise self._nb()

    async def read(self, app: str | None, *, last: int = 20) -> ListenState:
        raise self._nb()


@runtime_checkable
class Transcriber(Protocol):
    """Speech-to-text for capture chunks (s16le mono), slot ``stt``. Implemented by voice."""

    async def transcribe(self, pcm: bytes, *, rate: int, language: str | None = None) -> str:
        """Text of one chunk ("" for no speech); ``language`` None = detect. Must not block
        the loop it is awaited on: run the model in the voice worker and await the result.
        Raises JarvisError(what, fix) while the model is not ready."""
        ...


class NotBuiltTranscriber:
    async def transcribe(self, pcm: bytes, *, rate: int, language: str | None = None) -> str:
        raise errors.not_built("feature.stt")
