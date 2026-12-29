"""Speech: edge-tts, cut into sentences by stream2sentence, played by miniaudio (V3, V7, V9).

Plan 2110-2122, 2139-2141, 1595-1617:

* Antonio speaks Portuguese, Ryan English. Microsoft no longer lists Ryan; if he stops
  answering, Oliver (en-GB) takes over (docs/dev/libraries-desktop-audio.md).
* The first sentence goes out from 8 letters; one edge-tts request per sentence, with
  two more synthesized ahead while one plays.
* Playback uses a 60 ms buffer and stops within 0.03 s (``PlaybackDevice.stop``).
* The local Piper voice (sherpa-onnx) is heard within 1.5 s when edge-tts delivers no
  audio (V9): edge-tts gets 1.4 s, the last 0.1 s is for handing the clip to the sound
  device. The local voice then speaks until edge-tts answers again; without a local voice
  the text goes to a notification (plan 2654).
* With the echo-cancel module loaded, speech plays into ``jarvis_aec_sink``: the filter
  removes only what goes through its sink (``Player.route_to``).
* ``<show>...</show>`` goes to a notification and is never spoken.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import threading
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import numpy as np

log = logging.getLogger(__name__)

FIRST_AUDIO_TIMEOUT = 1.5  # V9: the local voice is heard within this when edge-tts is silent
PLAY_START = 0.1  # from a ready clip to the device's first callback (measured 1-20 ms, NULL backend)
EDGE_DEADLINE = FIRST_AUDIO_TIMEOUT - PLAY_START
LOCAL_HEAD_START = 0.6  # s before that deadline the local voice starts synthesizing
EDGE_DOWN_SECONDS = 30.0  # after a failure, the local voice speaks for this long before edge-tts is tried again
AHEAD = 2
BUFFER_MS = 60
#: miniaudio-python's ``buffersize_msec`` is one callback period (measured: 60 -> a
#: callback every 60 ms). The plan's 60 ms buffer is kept as 3 periods of 20 ms, so a
#: stop takes effect within one 20 ms period (plan: stops in 0.03 s).
PERIODS = 3
#: A play gives up this long after the clip should have ended: the device went quiet.
DEAD_MARGIN = 2.0
WAIT_STEP = 0.01  # how often a play checks for halt() and the deadline while it waits
EDGE_RATE = 24000
RYAN = "en-GB-RyanNeural"
OLIVER = "en-GB-OliverNeural"
BEEP_AFTER = 1.2
MIN_FIRST = 8

_SHOW = re.compile(r"<show>(.*?)</show>", re.S | re.I)


def split_show(text: str) -> tuple[str, list[str]]:
    """(text to speak, list of <show> parts)."""
    shown = [s.strip() for s in _SHOW.findall(text) if s.strip()]
    spoken = re.sub(r"\s{2,}", " ", _SHOW.sub(" ", text)).strip()
    return spoken, shown


def sentences(text: str, language: str = "pt") -> list[str]:
    """Cut ``text`` like the live stream: first fragment from 8 letters, numbers kept whole."""
    import stream2sentence

    if not text.strip():
        return []
    return [
        s.strip()
        for s in stream2sentence.generate_sentences(
            iter(text),
            tokenizer="rule-based",
            language="pt" if language == "pt" else "en",
            minimum_sentence_length=MIN_FIRST,
            minimum_first_fragment_length=MIN_FIRST,
            quick_yield_single_sentence_fragment=True,
            never_split_numbers=True,
        )
        if s.strip()
    ]


# --------------------------------------------------------------------------- voices


@dataclass
class Clip:
    pcm: np.ndarray  # int16 mono
    rate: int
    source: Literal["edge", "local", "beep"]
    first_audio: float = 0.0  # seconds from the request to the first audio byte


class EdgeVoice:
    """edge-tts, one request per sentence. Raises when no audio came within ``first_timeout``.

    Ryan is no longer listed by Microsoft. When he fails with an error from the service
    (not a timeout, which says nothing about the voice) the sentence is retried with
    Oliver; after ``RYAN_STRIKES`` such failures in a row, English stays on Oliver.
    """

    RYAN_STRIKES = 3

    def __init__(self, voices: dict[str, str]) -> None:
        self.voices = dict(voices)  # "pt" -> "pt-BR-AntonioNeural", "en" -> "en-GB-RyanNeural"
        self.ryan_failures = 0

    def voice(self, language: str) -> str:
        return self.voices.get(language) or self.voices.get("pt", "pt-BR-AntonioNeural")

    async def synth(self, text: str, language: str, *, first_timeout: float = FIRST_AUDIO_TIMEOUT) -> Clip:
        voice = self.voice(language)
        t0 = time.monotonic()
        try:
            clip = await self._synth(text, voice, first_timeout)
        except TimeoutError:
            raise
        except Exception:
            if voice != RYAN:
                raise
            self.ryan_failures += 1
            if self.ryan_failures >= self.RYAN_STRIKES:
                log.warning("edge-tts voice %s keeps failing; English now uses %s", RYAN, OLIVER)
                self.voices["en"] = OLIVER
            left = first_timeout - (time.monotonic() - t0)
            if left <= 0.2:
                raise
            return await self._synth(text, OLIVER, left)
        if voice == RYAN:
            self.ryan_failures = 0
        return clip

    async def _synth(self, text: str, voice: str, first_timeout: float) -> Clip:
        import edge_tts
        import miniaudio

        t0 = time.monotonic()
        stream = edge_tts.Communicate(text, voice, connect_timeout=5, receive_timeout=20, max_retries=0).stream()
        it = stream.__aiter__()
        mp3 = bytearray()
        first = 0.0

        async def until_audio() -> None:
            nonlocal first
            while True:
                chunk = await it.__anext__()
                if chunk["type"] == "audio" and (data := chunk.get("data")):
                    mp3.extend(data)
                    first = time.monotonic() - t0
                    return

        try:
            await asyncio.wait_for(until_audio(), first_timeout)
            async for chunk in it:
                if chunk["type"] == "audio" and (data := chunk.get("data")):
                    mp3.extend(data)
        finally:
            with contextlib.suppress(Exception):
                await stream.aclose()  # type: ignore[attr-defined]
        decoded = miniaudio.decode(
            bytes(mp3), output_format=miniaudio.SampleFormat.SIGNED16, nchannels=1, sample_rate=EDGE_RATE
        )
        return Clip(np.asarray(decoded.samples, np.int16), EDGE_RATE, "edge", first)


class LocalVoice:
    """Piper pt_BR (faber) through sherpa-onnx: the fallback voice (V9, K29)."""

    def __init__(self, model_dir: Path, *, threads: int = 2) -> None:
        import sherpa_onnx

        d = model_dir
        onnx = next(iter(sorted(d.glob("*.onnx"))))
        self._tts = sherpa_onnx.OfflineTts(
            sherpa_onnx.OfflineTtsConfig(
                model=sherpa_onnx.OfflineTtsModelConfig(
                    vits=sherpa_onnx.OfflineTtsVitsModelConfig(
                        model=str(onnx), tokens=str(d / "tokens.txt"), data_dir=str(d / "espeak-ng-data")
                    ),
                    num_threads=threads,
                ),
                max_num_sentences=1,
            )
        )
        self._lock = threading.Lock()

    def synth_sync(self, text: str) -> Clip:
        t0 = time.monotonic()
        with self._lock:
            out = self._tts.generate(text, sid=0, speed=1.0)
        pcm = (np.clip(np.asarray(out.samples, np.float32), -1, 1) * 32767).astype(np.int16)
        return Clip(pcm, int(out.sample_rate), "local", time.monotonic() - t0)

    async def synth(self, text: str) -> Clip:
        return await asyncio.get_running_loop().run_in_executor(None, self.synth_sync, text)


def beep(rate: int = EDGE_RATE, seconds: float = 0.12, hz: float = 880.0) -> Clip:
    """A short, soft tone: "understood, working on it" (plan 1617)."""
    t = np.arange(int(rate * seconds)) / rate
    env = np.minimum(1.0, np.minimum(t, seconds - t) / 0.01)
    return Clip((np.sin(2 * np.pi * hz * t) * env * 0.25 * 32767).astype(np.int16), rate, "beep")


# --------------------------------------------------------------------------- playback


def pulse_sink_id(sink: str) -> Any | None:
    """miniaudio's device id for the PulseAudio sink named ``sink``, or None when there is
    none. Read-only enumeration; the pulse id is the NUL-terminated sink name."""
    import miniaudio

    for dev in miniaudio.Devices(backends=[miniaudio.Backend.PULSEAUDIO]).get_playbacks():
        if bytes(miniaudio.ffi.buffer(dev["id"])).split(b"\0", 1)[0] == sink.encode():
            return dev["id"]
    return None


class Player:
    """miniaudio playback with a 60 ms buffer. ``play`` blocks (call it off the loop).

    ``halt`` returns at once: from the device's next callback on (one 20 ms period of the
    60 ms buffer) only silence goes out, and the play thread then stops the device.
    ``PlaybackDevice.stop`` itself blocks for about 42 ms (measured, NULL backend), so it
    is never called on the caller's thread. ``last_stop_seconds`` is the measured time
    from ``halt`` to the first silent callback.

    One clip plays at a time (the "working on it" beep and a sentence may ask together).
    A ``halt`` that comes while a play waits for its turn applies to that play too.
    """

    def __init__(self, *, backend: str = "auto", app_name: str = "jarvis", buffer_ms: int = BUFFER_MS) -> None:
        self.backend = backend
        self.app_name = app_name
        self.buffer_ms = buffer_ms
        self._halt = threading.Event()
        self._halted_at = 0.0
        self.position = 0  # frames played of the current clip
        self.last_stop_seconds = 0.0
        self.first_frame_at = 0.0  # time.monotonic() of the first audio handed to the device
        self.sink: str | None = None  # the PulseAudio sink speech goes to; None = default
        self._device_id: Any = None
        self._lock = threading.Lock()

    def route_to(self, sink: str | None, *, find: Callable[[str], Any | None] = pulse_sink_id) -> bool:
        """Play into ``sink`` (the echo-cancel sink) from the next clip on; None = the default
        output. False when the sink is not there (speech stays on the default output)."""
        if self.backend == "null" or sink == self.sink:
            return sink == self.sink
        device = find(sink) if sink else None
        if sink and device is None:
            log.warning("sink %s not found; speech plays on the default output", sink)
            self.sink, self._device_id = None, None
            return False
        self.sink, self._device_id = sink, device
        return True

    def _backends(self) -> list[Any] | None:
        import miniaudio

        if self.backend == "null":
            return [miniaudio.Backend.NULL]
        if self.backend == "pulse":
            return [miniaudio.Backend.PULSEAUDIO]
        return None

    def play(self, clip: Clip, *, start: int = 0) -> Literal["done", "halted"]:
        asked = time.perf_counter()
        with self._lock:
            if self._halt.is_set() and self._halted_at >= asked:
                self.position = start
                return "halted"  # halted while waiting for the other clip to finish
            return self._play(clip, start)

    def _play(self, clip: Clip, start: int) -> Literal["done", "halted"]:
        import miniaudio

        pcm = clip.pcm
        done = threading.Event()
        self._halt.clear()
        self.position = start
        self.first_frame_at = 0.0

        def gen() -> Any:
            required = yield b""
            while self.position < len(pcm):
                if self._halt.is_set():
                    self.last_stop_seconds = time.perf_counter() - self._halted_at
                    break
                chunk = pcm[self.position : self.position + required]
                if not self.first_frame_at:
                    self.first_frame_at = time.monotonic()
                self.position += len(chunk)
                if len(chunk) < required:
                    chunk = np.pad(chunk, (0, required - len(chunk)))
                required = yield chunk.tobytes()
            done.set()
            while True:
                required = yield bytes(required * 2)

        dev = miniaudio.PlaybackDevice(
            output_format=miniaudio.SampleFormat.SIGNED16,
            nchannels=1,
            sample_rate=clip.rate,
            buffersize_msec=self.buffer_ms // PERIODS,
            callback_periods=PERIODS,
            backends=[miniaudio.Backend.PULSEAUDIO] if self._device_id is not None else self._backends(),
            device_id=self._device_id,
            app_name=self.app_name,
        )
        g = gen()
        next(g)
        # The device may stop calling back (sound server restart, sink removed): never wait
        # past the clip's length plus a margin, and return at once on halt(), or the lock
        # stays held and every later sentence and beep waits for ever.
        deadline = time.monotonic() + (len(pcm) - start) / clip.rate + self.buffer_ms / 1000 + DEAD_MARGIN
        dead = False
        try:
            dev.start(g)
            while not done.wait(WAIT_STEP):
                if self._halt.is_set():
                    done.wait(self.buffer_ms / 1000)  # a live device goes silent within one callback
                    break
                if time.monotonic() > deadline:
                    dead = True
                    log.warning("the sound device stopped playing; skipping the rest of the clip")
                    break
            if not self._halt.is_set() and not dead:
                time.sleep(self.buffer_ms / 1000)  # let the last buffer drain
        finally:
            with contextlib.suppress(Exception):
                dev.stop()
            dev.close()
        return "halted" if self._halt.is_set() or dead else "done"

    def halt(self) -> None:
        """Cut the sound now (silence from the next device callback)."""
        self._halted_at = time.perf_counter()
        self._halt.set()


# --------------------------------------------------------------------------- speaker


Notify = Callable[[str, str], Awaitable[None]]


@dataclass
class _Item:
    text: str
    language: str
    turn_id: int | None
    task: asyncio.Task[Clip | None] | None = None


@dataclass
class SpeakStats:
    first_audio: list[float] = field(default_factory=list)  # per sentence, seconds
    sources: list[str] = field(default_factory=list)
    beeps: int = 0
    fell_back: int = 0


class Speaker:
    """Queue of sentences: synthesis two ahead, sequential playback, pause and resume.

    Runs on the audio loop. ``on_speaking(True/False)`` tells the pipeline when Jarvis
    starts and stops talking (barge-in watch and the follow-up window).
    """

    def __init__(
        self,
        player: Player,
        edge: EdgeVoice | None,
        local: LocalVoice | None,
        *,
        notify: Notify | None = None,
        on_speaking: Callable[[bool], None] | None = None,
        first_timeout: float = EDGE_DEADLINE,
    ) -> None:
        self.player = player
        self.edge = edge
        self.local = local
        self.notify = notify
        self.on_speaking = on_speaking or (lambda _on: None)
        self.first_timeout = first_timeout
        self.edge_down_until = 0.0
        self.stats = SpeakStats()
        self._queue: list[_Item] = []
        self._wake = asyncio.Event()
        self._resume = asyncio.Event()
        self._resume.set()
        self._worker: asyncio.Task[None] | None = None
        self._speaking = False
        self._paused_at: tuple[Clip, int] | None = None
        self._beep_timer: asyncio.TimerHandle | None = None

    # ---- public API (audio loop)

    @property
    def speaking(self) -> bool:
        return self._speaking

    @property
    def paused(self) -> bool:
        return not self._resume.is_set()

    @property
    def busy(self) -> bool:
        return self._speaking or bool(self._queue)

    def say(self, text: str, language: str, turn_id: int | None = None) -> None:
        self.cancel_beep()
        for s in sentences(text, language):
            item = _Item(s, language, turn_id)
            self._queue.append(item)
        self._prefetch()
        self._ensure_worker()
        self._wake.set()

    def stop(self) -> None:
        """Sound stops now; queued speech is dropped (plan 1659)."""
        for item in self._queue:
            if item.task is not None:
                item.task.cancel()
        self._queue.clear()
        self._paused_at = None
        self._resume.set()
        self.cancel_beep()
        self.player.halt()

    def pause(self) -> None:
        if self._resume.is_set():
            self._resume.clear()
            self.player.halt()

    def resume(self) -> None:
        self._resume.set()

    def beep_if_silent(self, after: float = BEEP_AFTER) -> None:
        """Arm the "working on it" tone: plays if nothing was said ``after`` seconds from now."""
        self.cancel_beep()
        loop = asyncio.get_running_loop()
        self._beep_timer = loop.call_later(after, lambda: loop.create_task(self._beep()))

    def cancel_beep(self) -> None:
        if self._beep_timer is not None:
            self._beep_timer.cancel()
            self._beep_timer = None

    async def idle(self) -> None:
        while self.busy:  # noqa: ASYNC110 - two flags owned by the worker; 10 ms is plenty
            await asyncio.sleep(0.01)

    async def close(self) -> None:
        self.stop()
        if self._worker is not None:
            self._worker.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._worker

    # ---- internals

    async def _beep(self) -> None:
        self._beep_timer = None
        if self.busy:
            return
        self.stats.beeps += 1
        await asyncio.get_running_loop().run_in_executor(None, self.player.play, beep())

    def _ensure_worker(self) -> None:
        if self._worker is None or self._worker.done():
            self._worker = asyncio.get_running_loop().create_task(self._run())

    def _prefetch(self) -> None:
        for item in self._queue[: AHEAD + 1]:
            if item.task is None:
                item.task = asyncio.get_running_loop().create_task(self._synth(item))

    async def _synth(self, item: _Item) -> Clip | None:
        use_edge = self.edge is not None and time.monotonic() >= self.edge_down_until
        if use_edge:
            assert self.edge is not None
            t0 = time.monotonic()
            loop = asyncio.get_running_loop()
            edge = loop.create_task(self.edge.synth(item.text, item.language, first_timeout=self.first_timeout))
            backup: asyncio.Task[Clip] | None = None
            try:
                # Piper needs about 0.3 s per sentence: start it before edge-tts's deadline so
                # the local voice is ready to play when edge-tts gives up (V9).
                await asyncio.wait({edge}, timeout=max(0.0, self.first_timeout - LOCAL_HEAD_START))
                if not edge.done() and self.local is not None:
                    backup = loop.create_task(self.local.synth(item.text))
                clip = await edge
                self.edge_down_until = 0.0
                return clip
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning(
                    "edge-tts gave no audio in %.1f s (%s); local voice takes over",
                    time.monotonic() - t0,
                    type(exc).__name__,
                )
                self.edge_down_until = time.monotonic() + EDGE_DOWN_SECONDS
                self.stats.fell_back += 1
                if backup is not None:
                    task, backup = backup, None
                    return await task
            finally:
                edge.cancel()
                if backup is not None:
                    backup.cancel()
        if self.local is not None:
            clip = await self.local.synth(item.text)
            return clip
        return None

    async def _run(self) -> None:
        loop = asyncio.get_running_loop()
        while True:
            if not self._queue:
                if self._speaking:
                    self._speaking = False
                    self.on_speaking(False)
                self._wake.clear()
                await self._wake.wait()
                continue
            item = self._queue[0]
            self._prefetch()
            assert item.task is not None
            try:
                clip = await item.task
            except asyncio.CancelledError:
                if self._queue and self._queue[0] is item:
                    self._queue.pop(0)
                continue
            except Exception:
                log.exception("speech synthesis failed")
                clip = None
            if not self._queue or self._queue[0] is not item:
                continue  # stopped while synthesizing
            if clip is None:
                self._queue.pop(0)
                if self.notify is not None:
                    await self.notify(item.text, "")
                continue
            self.stats.first_audio.append(clip.first_audio)
            self.stats.sources.append(clip.source)
            if not self._speaking:
                self._speaking = True
                self.on_speaking(True)
            start = 0
            while True:
                await self._resume.wait()
                if not self._queue or self._queue[0] is not item:
                    break
                result = await loop.run_in_executor(None, lambda s=start, c=clip: self.player.play(c, start=s))
                if result == "done":
                    break
                if not self._resume.is_set():  # paused: resume a little before where it stopped
                    start = max(0, self.player.position - int(0.3 * clip.rate))
                    continue
                break  # stopped
            if self._queue and self._queue[0] is item:
                self._queue.pop(0)
