"""Microphone capture: parec on two sources, 16 kHz mono, 32 ms blocks, 2 s ring buffer.

Plan 2085-2132. The raw source hears the name and the request. The echo-cancelled
source (``jarvis_aec_source``, created with PipeWire's echo-cancel module) only notices
that someone talks over Jarvis, because the filter also muffles the person's voice.

Which microphone: the PC's or a USB one. A Bluetooth headset's mic opens only during a
call: opening it switches the headset to its voice profile, with worse sound.

Closing the streams (mute) ends the parec processes, so GNOME's mic indicator goes away.
"""

from __future__ import annotations

import asyncio
import logging
import shutil
import subprocess
import sys
import threading
import wave
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

log = logging.getLogger(__name__)

RATE = 16000
BLOCK = 512  # 32 ms at 16 kHz: the Silero window and the parec read size
BLOCK_SECONDS = BLOCK / RATE
RING_SECONDS = 2.0
CLIENT_NAME = "jarvis"

AEC_SOURCE = "jarvis_aec_source"
AEC_SINK = "jarvis_aec_sink"
AEC_MODULE = "module-echo-cancel"


class RingBuffer:
    """The last ``seconds`` of audio, addressed by absolute sample index."""

    def __init__(self, seconds: float = RING_SECONDS, rate: int = RATE) -> None:
        self.size = int(seconds * rate)
        self._buf = np.zeros(self.size, np.float32)
        self.total = 0  # samples written since the start

    def extend(self, block: np.ndarray) -> None:
        n = len(block)
        if n >= self.size:
            self._buf[:] = block[-self.size :]
        else:
            start = self.total % self.size
            first = min(n, self.size - start)
            self._buf[start : start + first] = block[:first]
            self._buf[: n - first] = block[first:]
        self.total += n

    @property
    def oldest(self) -> int:
        return max(0, self.total - self.size)

    def since(self, sample: int) -> np.ndarray:
        """Audio from absolute ``sample`` (clamped to what is still kept) to now."""
        sample = max(sample, self.oldest)
        n = self.total - sample
        if n <= 0:
            return np.zeros(0, np.float32)
        end = self.total % self.size
        idx = (np.arange(end - n, end)) % self.size
        return self._buf[idx].copy()

    def last(self, seconds: float) -> np.ndarray:
        return self.since(self.total - int(seconds * RATE))


# --------------------------------------------------------------------------- sources


@dataclass(frozen=True)
class Source:
    name: str
    description: str = ""
    bluetooth: bool = False
    monitor: bool = False  # a sink's monitor, never a microphone


def source_from_pulse(info: Any) -> Source:
    """Build a ``Source`` from a pulsectl source info object."""
    props = dict(getattr(info, "proplist", {}) or {})
    name = str(info.name)
    bt = props.get("device.bus") == "bluetooth" or name.startswith("bluez_")
    monitor = getattr(info, "monitor_of_sink", 0xFFFFFFFF) not in (None, 0xFFFFFFFF) or name.endswith(".monitor")
    return Source(name, str(getattr(info, "description", "")), bluetooth=bt, monitor=monitor)


def choose_source(
    sources: Sequence[Source], *, configured: str = "auto", default: str | None = None, in_call: bool = False
) -> Source | None:
    """The raw mic to open. Never a monitor or the AEC source; Bluetooth only in calls."""
    usable = [s for s in sources if not s.monitor and s.name != AEC_SOURCE and (in_call or not s.bluetooth)]
    if configured and configured != "auto":
        return next((s for s in usable if s.name == configured), None)
    return next((s for s in usable if s.name == default), None) or (usable[0] if usable else None)


def capture_command(source: str, *, parec: str | None = None, pw_record: str | None = None) -> list[str]:
    """The command that streams ``source`` as s16le 16 kHz mono to stdout."""
    parec = parec if parec is not None else shutil.which("parec")
    if parec:
        return [
            parec,
            f"--device={source}",
            "--format=s16le",
            f"--rate={RATE}",
            "--channels=1",
            f"--client-name={CLIENT_NAME}",
            "--latency-msec=32",
            "--raw",
        ]
    # shortcut: pw-record is used only when parec is missing (pulseaudio-utils not installed);
    # its --target with a source name is unverified on a live mic. Drop when the installer
    # guarantees pulseaudio-utils.
    pw_record = pw_record if pw_record is not None else shutil.which("pw-record")
    if pw_record:
        return [pw_record, f"--target={source}", f"--rate={RATE}", "--channels=1", "--format=s16", "-"]
    raise FileNotFoundError("parec")


BlockHandler = Callable[[np.ndarray], None]


class ParecStream:
    """One capture process; a reader thread turns stdout into float32 blocks of 512."""

    def __init__(
        self,
        command: list[str],
        on_block: BlockHandler,
        *,
        name: str = "mic",
        on_end: Callable[[], None] | None = None,
    ) -> None:
        self.command = command
        self.on_block = on_block
        self.name = name
        self.on_end = on_end  # the process ended on its own (not by close()); reader thread
        self.proc: subprocess.Popen[bytes] | None = None
        self._thread: threading.Thread | None = None
        self.ended = threading.Event()

    def start(self) -> None:
        self.proc = subprocess.Popen(
            self.command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL
        )
        self._thread = threading.Thread(target=self._read, name=f"parec-{self.name}", daemon=True)
        self._thread.start()

    def _read(self) -> None:
        assert self.proc is not None and self.proc.stdout is not None
        need = BLOCK * 2
        out = self.proc.stdout
        try:
            while True:
                data = out.read(need)
                if not data or len(data) < need:
                    break
                self.on_block(np.frombuffer(data, "<i2").astype(np.float32) / 32768.0)
        except Exception:
            log.exception("capture %s failed", self.name)
        finally:
            if self.proc is not None and self.on_end is not None:  # close() clears proc first
                self.on_end()
            self.ended.set()

    @property
    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def close(self, timeout: float = 1.0) -> None:
        proc, self.proc = self.proc, None
        if proc is None:
            return
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout)
        if self._thread is not None:
            self._thread.join(timeout)


class Microphone:
    """The raw stream plus (when present) the echo-cancelled one. Blocks arrive as
    ``on_block(raw, aec)`` on the raw reader thread; the latest AEC block is paired."""

    def __init__(
        self,
        on_block: Callable[[np.ndarray, np.ndarray | None], None],
        *,
        on_end: Callable[[], None] | None = None,
    ) -> None:
        self.on_block = on_block
        self.on_end = on_end  # the raw capture ended without close() (source gone, parec died)
        self.raw: ParecStream | None = None
        self.aec: ParecStream | None = None
        self.source: str | None = None
        self._aec_blocks: list[np.ndarray] = []
        self._lock = threading.Lock()

    @property
    def open(self) -> bool:
        return self.raw is not None and self.raw.alive

    def start(
        self, source: str, *, aec_source: str | None = None, command: Callable[[str], list[str]] = capture_command
    ) -> None:
        self.close()
        self.source = source
        if aec_source:
            self.aec = ParecStream(command(aec_source), self._on_aec, name="aec")
            self.aec.start()
        self.raw = ParecStream(command(source), self._on_raw, name="raw", on_end=self.on_end)
        self.raw.start()

    def _on_aec(self, block: np.ndarray) -> None:
        with self._lock:
            self._aec_blocks.append(block)
            del self._aec_blocks[:-8]

    def _on_raw(self, block: np.ndarray) -> None:
        aec = None
        if self.aec is not None:
            with self._lock:
                aec = self._aec_blocks.pop(0) if self._aec_blocks else None
        self.on_block(block, aec)

    def close(self) -> None:
        for stream in (self.raw, self.aec):
            if stream is not None:
                stream.close()
        self.raw = self.aec = None
        self.source = None


# --------------------------------------------------------------------------- echo cancel


def aec_module_args(mic_source: str, speaker_sink: str) -> str:
    """Arguments for pipewire-pulse's module-echo-cancel (names from the module's help)."""
    return (
        f"source_name={AEC_SOURCE} sink_name={AEC_SINK} "
        f"source_master={mic_source} sink_master={speaker_sink} "
        "aec_method=webrtc rate=16000 channels=1"
    )


async def load_aec(pulse: Any, mic_source: str, speaker_sink: str) -> int:
    """Create the echo-cancelled source and sink. Ends with the pulse client's module
    unload (``unload_aec``). jarvis doctor offers it; nothing loads it implicitly."""
    return int(await pulse.module_load(AEC_MODULE, aec_module_args(mic_source, speaker_sink)))


async def unload_aec(pulse: Any, index: int) -> None:
    await pulse.module_unload(index)


async def list_sources() -> tuple[list[Source], str | None, str | None]:
    """(sources, default source name, default sink name), read-only over pulsectl."""
    import pulsectl_asyncio

    async with pulsectl_asyncio.PulseAsync(CLIENT_NAME) as pulse:
        info: Any = await pulse.server_info()
        sources = [source_from_pulse(s) for s in await pulse.source_list()]
        return sources, info.default_source_name, info.default_sink_name


#: Seconds between tries while the sound server is away.
WATCH_RETRY = (2.0, 5.0, 10.0, 30.0)


async def watch_sources(on_change: Callable[[], None], *, retry: Sequence[float] = WATCH_RETRY) -> None:
    """Call ``on_change`` when a source comes or goes, the server changes (a new default
    source), and each time the sound server is reached again (it may have restarted).
    Read-only subscription; runs until cancelled (plan 2654: "Evento do sistema de som")."""
    import pulsectl
    import pulsectl_asyncio

    attempt = 0
    while True:
        try:
            async with pulsectl_asyncio.PulseAsync(f"{CLIENT_NAME}-mic-watch") as pulse:
                mask: Any = pulsectl.PulseEventMaskEnum  # an EnumValue table, not a real Enum
                events = pulse.subscribe_events(mask.source, mask.server)
                attempt = 0
                on_change()
                async for ev in events:
                    # A source "change" is mostly its volume or level: not a new microphone.
                    if ev.facility == "server" or ev.t in ("new", "remove"):
                        on_change()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # no sound server (yet): try again, once-per-outage warning
            log.log(logging.WARNING if attempt == 0 else logging.DEBUG, "microphone watch: %s", exc)
        await asyncio.sleep(retry[min(attempt, len(retry) - 1)])
        attempt += 1


# --------------------------------------------------------------------------- fixtures


def read_wav(path: Path) -> np.ndarray:
    """A 16 kHz mono int16 WAV as float32."""
    with wave.open(str(path), "rb") as w:
        if w.getframerate() != RATE or w.getnchannels() != 1 or w.getsampwidth() != 2:
            raise ValueError(f"{path}: need 16 kHz mono 16-bit")
        return np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(np.float32) / 32768.0


def blocks(audio: np.ndarray) -> Iterator[np.ndarray]:
    for i in range(0, len(audio) - BLOCK + 1, BLOCK):
        yield audio[i : i + BLOCK]


def file_mic_command(path: str) -> Callable[[str], list[str]]:
    """A capture command that plays a WAV file in real time instead of a microphone.
    Used with ``JARVIS_MIC_FILE`` for daemon runs on fixture audio."""
    script = (
        "import sys,time,wave\n"
        "w=wave.open(sys.argv[1]);n=512\n"
        "while True:\n"
        " d=w.readframes(n)\n"
        " if not d: break\n"
        " sys.stdout.buffer.write(d);sys.stdout.buffer.flush();time.sleep(n/16000)\n"
        "z=bytes(1024)\n"
        "while True: sys.stdout.buffer.write(z);sys.stdout.buffer.flush();time.sleep(0.032)\n"
    )
    return lambda _source: [sys.executable, "-c", script, path]
