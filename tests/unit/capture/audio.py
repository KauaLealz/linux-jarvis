"""Fixture audio and fake parec processes (no device is ever opened)."""

from __future__ import annotations

import asyncio

import numpy as np

from linux_jarvis.audio.capture.track import RATE


def tone(seconds: float, amp: int = 8000, freq: float = 440.0) -> bytes:
    n = int(seconds * RATE)
    wave = amp * np.sin(2 * np.pi * freq * np.arange(n) / RATE)
    return wave.astype("<i2").tobytes()


def silence(seconds: float) -> bytes:
    return bytes(int(seconds * RATE) * 2)


class FakeParec:
    """Yields ``pcm`` in small reads, then blocks until terminated (like a live stream)
    or ends right away when ``eof`` is set (the stream went away)."""

    def __init__(self, pcm: bytes, *, eof: bool = False, gate: asyncio.Event | None = None) -> None:
        self.pcm = pcm
        self.gate = gate
        self.pos = 0
        self.eof = eof
        self.terminated = asyncio.Event()

    async def read(self, n: int) -> bytes:
        await asyncio.sleep(0)
        if self.gate is not None:
            await self.gate.wait()
        if self.pos < len(self.pcm):
            data = self.pcm[self.pos : self.pos + n]
            self.pos += len(data)
            return data
        if not self.eof:
            await self.terminated.wait()
        return b""

    def terminate(self) -> None:
        self.terminated.set()

    async def wait(self) -> int:
        return 0
