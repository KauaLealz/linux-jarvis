"""Call detection (O1, plan 2222-2223): the same process with the microphone open and
sound playing for more than 1.2 s is a call. Pure and clock-free, so tests drive it."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field

from linux_jarvis.audio.capture.pulse import Stream

CALL_SECONDS = 1.2


@dataclass(frozen=True)
class CallChange:
    started: bool  # False: the call ended (the app released the microphone)
    pid: int | None
    app: str


@dataclass
class CallDetector:
    seconds: float = CALL_SECONDS
    _both_since: dict[str, float] = field(default_factory=dict)
    _calls: dict[str, Stream] = field(default_factory=dict)  # process -> one of its streams

    def in_call(self, process: str | None) -> bool:
        return process is not None and process in self._calls

    def update(self, streams: Iterable[Stream], now: float) -> list[CallChange]:
        playing: dict[str, Stream] = {}
        recording: set[str] = set()
        for s in streams:
            key = s.process
            if key is None:
                continue
            if s.kind == "play":
                playing.setdefault(key, s)
            else:
                recording.add(key)
        changes: list[CallChange] = []
        for key, s in playing.items():
            if key not in recording:
                continue
            since = self._both_since.setdefault(key, now)
            if key not in self._calls and now - since >= self.seconds:
                self._calls[key] = s
                changes.append(CallChange(True, s.pid, s.app))
        for key in list(self._both_since):
            if key not in recording or key not in playing:
                del self._both_since[key]
        for key, s in list(self._calls.items()):
            if key not in recording:  # the mic was released: the call is over
                del self._calls[key]
                changes.append(CallChange(False, s.pid, s.app))
        return changes
