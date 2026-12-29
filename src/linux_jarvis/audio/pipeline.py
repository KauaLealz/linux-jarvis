"""The voice loop: from microphone blocks to a request, a direct command or a pause.

Runs on the audio thread's asyncio loop; ``feed`` gets one 32 ms block of the raw mic
and of the echo-cancelled source. What it does depends on the moment (plan 2147-2160):

* idle: only the name opens a request (``wake``); what follows it is the request;
* listening (after the name, Super+J or ``jarvis talk``): the next phrase is the request;
* working in silence: the name and the direct commands are heard, the rest is ignored;
* speaking: any voice on the echo-cancelled source pauses the speech (``bargein``);
* follow-up: for 8 s after an answer, a phrase without the name is the next request (V4).

Time inside the loop is the sample count of the mic, so recordings replay exactly.
Everything outside (Claude, tools, events, notifications) goes through ``VoiceHost``.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import shutil
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Literal, Protocol

import numpy as np

from linux_jarvis.audio import commands, phonetic, stt, wake
from linux_jarvis.audio.bargein import RESUME_AFTER_NOISE, BargeDetector, Gate, Outcome, decide, rms
from linux_jarvis.audio.commands import Do, Match
from linux_jarvis.audio.events import AppPermissionRequested, ModeRequested, VoicePaused, VoiceResumed
from linux_jarvis.audio.mic import RATE, RingBuffer
from linux_jarvis.audio.names import NameCorrector
from linux_jarvis.audio.tts import Speaker
from linux_jarvis.audio.vad import PRE_ROLL, Endpointer, Kind
from linux_jarvis.core.events import Event, ListenRequested, MuteRequested, OfferReplied, WatchIntervalChanged

log = logging.getLogger(__name__)

FOLLOW_UP = 8.0
WAKE_LOOKBACK = 0.5
TRANSCRIPT_WAKE_SECONDS = 8.0
JOIN_GAP = 0.6
WAKE_LAG = 0.6  # the wake score peaks up to ~0.4 s after the word ends


class State(StrEnum):
    IDLE = "idle"
    LISTENING = "listening"
    WORKING = "working"
    FOLLOW_UP = "follow_up"


class VoiceHost(Protocol):
    """What the loop needs from the daemon. Methods are called on the audio loop and must
    hand work to the core loop themselves."""

    def submit(self, text: str, language: str) -> None: ...

    async def run(self, command: str, language: str) -> bool:
        """``tools.call("run", ...)`` for a direct command. True when it worked."""
        ...

    def post(self, event: Event) -> None: ...

    def stop_request(self) -> None:
        """Cancel the running request (like ``jarvis stop``)."""
        ...

    def notify(self, title: str, body: str) -> None: ...

    def heard(self, text: str, language: str, seconds: float, route: str) -> None: ...

    def wake(self, score: float, source: str) -> None:
        """The name was heard (duck other apps, prefetch the window)."""
        ...

    def idle(self) -> None:
        """Nothing more to do for this request (restore volumes)."""
        ...

    def in_call(self) -> bool: ...

    def locked(self) -> bool: ...

    def quiet(self) -> bool: ...

    def answer(self, said: str) -> None:
        """A spoken "yes" or "no" to the open question of a voice request."""
        ...


class Scorer(Protocol):
    def score(self, block: np.ndarray) -> float: ...

    def reset(self) -> None: ...


@dataclass
class Thresholds:
    answer: float = wake.ANSWER
    confirm: float = wake.CONFIRM


@dataclass
class _Barge:
    trigger: int  # sample where the voice was noticed
    start: int
    endpointer: Endpointer = field(default_factory=Endpointer)
    chunks: list[np.ndarray] = field(default_factory=list)  # raw mic from the trigger on (clean once paused)
    head: np.ndarray = field(default_factory=lambda: np.zeros(0, np.float32))  # echo-cancelled, before the pause
    paused_wall: float = field(default_factory=time.monotonic)


@dataclass
class Timing:
    """Measurements of the last utterance, for evidence and the time budget log."""

    end_to_text: float = 0.0  # seconds from the end of speech to the final transcription
    barge_latency: float = 0.0  # seconds from the user's voice start to the pause (sample clock)
    barge_trigger_sample: int = 0
    retried: bool = False


class Pipeline:
    def __init__(
        self,
        *,
        speech: object,
        transcribe: stt.Transcribe,
        host: VoiceHost,
        wake_model: Scorer | None = None,
        barge: BargeDetector | None = None,
        raw_gate: Gate | None = None,
        speaker: Speaker | None = None,
        names: NameCorrector | None = None,
        prefix: np.ndarray | None = None,
        thresholds: Thresholds | None = None,
        follow_up: float = FOLLOW_UP,
        template: wake.TemplateDetector | None = None,
        transcript_wake: bool = False,
        clock: Callable[[], dt.datetime] = dt.datetime.now,
    ) -> None:
        self.speech = speech  # SpeechDetector-like on the raw mic
        self.transcribe = transcribe
        self.host = host
        self.wake_model = wake_model
        self.barge_detector = barge
        # Barge-in on the raw mic (no echo-cancelled source): only with a gate calibrated on
        # the raw echo. None: no barge-in without the echo-cancelled source, since the raw
        # mic hears Jarvis's own voice from the speakers.
        self.raw_gate = raw_gate
        self.speaker = speaker
        self.names = names or NameCorrector()
        self.prefix = prefix
        self.thresholds = thresholds or Thresholds()
        self.follow_up = follow_up
        self.template = template
        # shortcut: with neither the Portuguese model nor the user's templates, "Jarvis" said
        # the Portuguese way is found by transcribing short phrases and looking for the name
        # (research: 11 of 18, no false alarm in 30 phrases). Off once jarvis_pt.onnx ships.
        self.transcript_wake = transcript_wake
        self.clock = clock
        self.playerctl = shutil.which("playerctl") is not None
        self.ring = RingBuffer()
        self.aec_ring = RingBuffer()
        self.endpointer = Endpointer()
        self.speculator = stt.Speculator(transcribe)
        self.state = State.IDLE
        self.listen_until = 0  # sample
        self.turn_id: int | None = None
        self.offer_open = False  # watch made an offer: "pode" / "agora não" answer it
        self.question_open = False  # a voice request asks: "sim" / "não" answer it
        self.timing = Timing()
        self._utt: list[np.ndarray] | None = None
        self._wake_best = 0.0
        self._wake_sample = -(10**9)
        self._wake_armed = True
        self._head: tuple[int, int, np.ndarray] | None = None  # short unnamed phrase, may be "Jarvis,"
        self._barge: _Barge | None = None
        self._was_speaking = False
        self._tasks: set[asyncio.Task[None]] = set()
        self._order = asyncio.Lock()  # utterances are handled one by one, in the order spoken

    # ------------------------------------------------------------------ control

    @property
    def now(self) -> int:
        return self.ring.total

    @property
    def speaking(self) -> bool:
        return self.speaker is not None and self.speaker.speaking

    def talk(self) -> None:
        """Super+J / ``jarvis talk``: the next phrase is a request, no name needed."""
        self._listen(source="talk")

    def request_started(self, turn_id: int | None) -> None:
        self.turn_id = turn_id
        self.state = State.WORKING

    def request_done(self) -> None:
        self.turn_id = None
        if self.speaking or (self.speaker is not None and self.speaker.busy):
            self.state = State.FOLLOW_UP  # the window starts when the speech ends
            self.listen_until = 0
        else:
            self._start_follow_up()

    def stop(self) -> None:
        """``jarvis stop`` / Super+Shift+J / "para tudo": silence now, drop the queue."""
        if self.speaker is not None:
            self.speaker.stop()
        self._barge = None
        self.state = State.IDLE

    def speaking_changed(self, on: bool) -> None:
        """Called by the speaker. When speech ends, the follow-up window opens."""
        if on:
            return
        self.endpointer.reset()  # what the raw mic heard while speaking was mostly echo
        self._utt = None
        if self._barge is None and self.state in (State.FOLLOW_UP, State.IDLE) and self.turn_id is None:
            self._start_follow_up()

    def _start_follow_up(self) -> None:
        self.state = State.FOLLOW_UP
        self.listen_until = self.now + int(self.follow_up * RATE)

    def _listen(self, *, source: str, score: float = 1.0, announce: bool = True) -> None:
        self.state = State.LISTENING
        self.listen_until = self.now + int(self.follow_up * RATE)
        if announce:
            self.host.wake(score, source)

    # ------------------------------------------------------------------ blocks

    def feed(self, raw: np.ndarray, aec: np.ndarray | None = None) -> None:
        self.ring.extend(raw)
        self.aec_ring.extend(aec if aec is not None else raw)
        now = self.now
        speaking = self.speaking
        if self._was_speaking and not speaking and self.speaker is not None and not self.speaker.paused:
            self.speaking_changed(False)
        self._was_speaking = speaking

        can_barge = aec is not None or self.raw_gate is not None
        if self.barge_detector is not None and (self._barge is not None or (speaking and can_barge)):
            self._feed_barge(raw, aec, now)
        if self._utt is not None:
            self._utt.append(raw)

        if self.wake_model is not None and not speaking and self._barge is None:
            score = self.wake_model.score(raw)
            if not self._wake_armed:
                self._wake_armed = score < self.thresholds.confirm
            elif score >= self.thresholds.confirm and score > self._wake_best:
                self._wake_best, self._wake_sample = score, now

        voiced = bool(self.speech.feed(raw))  # type: ignore[attr-defined]
        if speaking or self._barge is not None:
            return  # the raw mic hears Jarvis now; the echo-cancelled source decides
        for mark in self.endpointer.update(voiced, now):
            if mark.kind is Kind.START:
                self._utt = [self.ring.since(mark.start)]
            elif mark.kind is Kind.EARLY and self._utt is not None and self._relevant(mark.start):
                self.speculator.start(mark.start, now, np.concatenate(self._utt))
            elif mark.kind is Kind.RESUME:
                self.speculator.drop()
            elif mark.kind is Kind.END and self._utt is not None:
                audio = np.concatenate(self._utt)[: mark.sample - mark.start + int(0.15 * RATE)]
                self._utt = None
                self._spawn(self._finish(mark.start, mark.sample, audio))
        listening = self.state in (State.LISTENING, State.FOLLOW_UP) and not self.endpointer.active
        if listening and self.listen_until and now > self.listen_until:
            self.state = State.WORKING if self.turn_id is not None else State.IDLE
            self.listen_until = 0
            if self.turn_id is None:
                self.host.idle()

    def _wake_in(self, start: int, end: int) -> float:
        if start - int(WAKE_LOOKBACK * RATE) <= self._wake_sample <= end + int(WAKE_LAG * RATE):
            return self._wake_best
        return 0.0

    def _consume_wake(self) -> None:
        """One detection opens one utterance: forget it and wait for the score to fall."""
        self._wake_best, self._wake_sample = 0.0, -(10**9)
        self._wake_armed = False
        if self.wake_model is not None:
            self.wake_model.reset()

    def _relevant(self, start: int) -> bool:
        if self.state in (State.LISTENING, State.FOLLOW_UP, State.WORKING) or self.transcript_wake:
            return True
        return self._wake_in(start, self.now) > 0.0

    # ------------------------------------------------------------------ one utterance

    def _spawn(self, coro: object) -> None:
        task = asyncio.get_running_loop().create_task(coro)  # type: ignore[arg-type]
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def drain(self) -> None:
        while self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)

    async def _text_of(
        self, audio: np.ndarray, start: int, end: int, *, early: bool = True
    ) -> tuple[str, Match | None]:
        loop = asyncio.get_running_loop()
        t0 = time.monotonic()
        if early:
            text = await loop.run_in_executor(None, self.speculator.result, start, end, audio)
        else:
            text = await loop.run_in_executor(None, self.transcribe, audio)
        m = self._match(text)
        self.timing.retried = False
        if m is None and self.prefix is not None and stt.is_short(audio):
            prefix = self.prefix
            again = await loop.run_in_executor(None, stt.with_prefix, self.transcribe, audio, prefix)
            self.timing.retried = True
            if again:
                m2 = self._match(again)
                if m2 is not None or not phonetic.is_latin(text) or not text:
                    text, m = again, m2
        self.timing.end_to_text = time.monotonic() - t0
        return text, m

    def _match(self, text: str) -> Match | None:
        return commands.match(wake.strip_name(text), offer=self.offer_open, question=self.question_open)

    async def _finish(self, start: int, end: int, audio: np.ndarray) -> None:
        async with self._order:
            await self._handle(start, end, audio)

    async def _handle(self, start: int, end: int, audio: np.ndarray) -> None:
        state = self.state
        in_window = state in (State.LISTENING, State.FOLLOW_UP) and start <= self.listen_until
        wake_score = self._wake_in(start, end)
        if wake_score:
            self._consume_wake()
        seconds = (end - start) / RATE
        if not wake_score and self.template is not None and not in_window:
            head = audio[: int((PRE_ROLL + 1.2) * RATE)]
            score = await asyncio.get_running_loop().run_in_executor(None, self.template.score, head)
            wake_score = score if score >= self.thresholds.confirm else 0.0
        named = wake_score > 0.0
        by_text = not named and not in_window and self.transcript_wake and seconds <= TRANSCRIPT_WAKE_SECONDS
        head, self._head = self._head, None
        if by_text and head is not None and start <= head[1] + int(JOIN_GAP * RATE):
            # "Jarvis, abre..." with a comma pause: alone, "Jarvis" comes out as "Já vi".
            tail = int(0.15 * RATE)
            audio = np.concatenate([head[2], audio[max(0, head[1] + tail - start) :]])
            start = head[0]
            seconds = (end - start) / RATE
        if not (in_window or named or by_text or state is State.WORKING):
            self.speculator.drop()
            return
        text, m = await self._text_of(audio, start, end)
        if by_text and wake.has_name(" ".join(text.split()[:2])):
            named, wake_score = True, self.thresholds.confirm
            self._consume_wake()
        elif by_text and state is not State.WORKING:
            if seconds <= stt.SHORT_SECONDS + PRE_ROLL:
                self._head = (start, end, audio)
            return  # people talking, not to Jarvis: nothing is kept
        if named and wake_score < self.thresholds.answer and not wake.has_name(text):
            self.host.heard(text, stt.language_of(text), seconds, "ignored")
            return  # 0.5-0.95 and the transcription has no name: not for us
        if named:
            self.host.wake(wake_score, "wake")
        request = self.names.correct(wake.strip_name(text)) if named else self.names.correct(text)
        language = stt.language_of(request or text)
        if m is not None:
            await self._command(m, language, seconds)
            return
        if state is State.WORKING and not named:
            self.host.heard(text, language, seconds, "ignored")
            return
        if not request:
            if named:  # only the name: listen for the request
                self._listen(source="wake", score=wake_score, announce=False)
            return
        if self.host.locked():  # the request waits for the unlock (plan: "esperam você desbloquear")
            self.host.heard(request, language, seconds, "held")
            self.host.submit(request, language)
            self.state = State.IDLE
            self.host.idle()
            return
        self.host.heard(request, language, seconds, "request")
        self.state = State.WORKING
        self.listen_until = 0
        if self.speaker is not None and not self.host.quiet():
            self.speaker.beep_if_silent()
        self.host.submit(request, language)

    # ------------------------------------------------------------------ direct commands

    async def _command(self, m: Match, language: str, seconds: float, *, route: str = "command") -> None:
        if self.host.locked() and m.do not in commands.SOUND:
            self.host.heard(m.text, language, seconds, "ignored")
            return
        self.host.heard(m.text, language, seconds, f"{route}:{m.do.value}")
        if m.do is Do.STOP:
            self.stop()
            self.host.stop_request()
        elif m.do is Do.RESUME:
            if self.speaker is not None:
                self.speaker.resume()
            self.host.post(VoiceResumed(turn_id=self.turn_id))
        elif m.do is Do.MUTE:
            self.host.post(MuteRequested(on=True, source="voice"))
        elif m.do is Do.LISTEN_OFF:
            self.host.post(ListenRequested(on=False))
        elif m.do is Do.WATCH_OFF:
            self.host.post(WatchIntervalChanged(seconds=None))
        elif m.do is Do.WATCH_EVERY:
            seconds = float(m.value or 0)
            if commands.WATCH_MIN <= seconds <= commands.WATCH_MAX:
                self.host.post(WatchIntervalChanged(seconds=seconds))
            else:
                self._answer(commands.say_watch_range(language), language)
        elif m.do in commands.OFFER:
            self.offer_open = False
            reply: Literal["yes", "not_now", "never"] = (
                "yes" if m.do is Do.OFFER_YES else "not_now" if m.do is Do.OFFER_NOT_NOW else "never"
            )
            self.host.post(OfferReplied(offer_id=0, reply=reply))  # 0 = the latest open offer
        elif m.do in commands.QUESTION:
            self.host.answer("yes" if m.do is Do.ANSWER_YES else "no")
        elif m.do in commands.MODES:
            until = float(m.value) if m.value else None
            self.host.post(ModeRequested(mode=m.do.value.removeprefix("mode_"), seconds=until))
        elif m.do in commands.PERMISSION:
            self.host.post(
                AppPermissionRequested(
                    name=m.name, permission=commands.PERMISSION[m.do], text=m.text, language=language
                )
            )
        elif m.do in (Do.TIME, Do.DATE):
            now = self.clock()
            self._answer(
                commands.say_time(now, language) if m.do is Do.TIME else commands.say_date(now, language), language
            )
        else:
            players = None
            if m.do in (Do.MEDIA_PAUSE, Do.MEDIA_NEXT) and not self.playerctl:
                try:
                    players = await commands.mpris_players()
                except Exception:
                    log.warning("could not list the media players")
            for line in commands.run_commands(m, playerctl=self.playerctl, players=players):
                await self.host.run(line, language)
        if self.turn_id is None and self._barge is None and m.do is not Do.RESUME:
            self.state = State.IDLE
            self.host.idle()

    def _answer(self, text: str, language: str) -> None:
        if self.speaker is None or self.host.quiet():
            self.host.notify(text, "")
        else:
            self.speaker.say(text, language)

    # ------------------------------------------------------------------ barge-in

    def _feed_barge(self, raw: np.ndarray, aec: np.ndarray | None, now: int) -> None:
        assert self.barge_detector is not None
        if aec is not None:
            voice = self.barge_detector.feed(aec)
        elif self.raw_gate is not None:
            voice = self.barge_detector.feed(raw, gate=self.raw_gate)
        else:
            voice = False  # no echo-free block this time (the stream lagged): counts as silence
        b = self._barge
        if b is None:
            if not voice:
                return
            start = max(0, now - int(PRE_ROLL * RATE))
            b = self._barge = _Barge(trigger=now, start=start, head=self.aec_ring.since(start))
            b.endpointer.update(True, now)
            if self.speaker is not None:
                self.speaker.pause()
            self.host.post(VoicePaused(turn_id=self.turn_id))
            self.timing.barge_trigger_sample = now
            return
        b.chunks.append(raw)
        for mark in b.endpointer.update(voice, now):
            if mark.kind is Kind.END:
                audio = _splice(b.head, b.chunks)[: mark.sample - b.start + int(0.15 * RATE)]
                self._spawn(self._finish_barge(b, audio))
                self._barge = None
                self.barge_detector.reset()
                return

    async def _finish_barge(self, b: _Barge, audio: np.ndarray) -> None:
        async with self._order:
            await self._handle_barge(b, audio)

    async def _handle_barge(self, b: _Barge, audio: np.ndarray) -> None:
        loop = asyncio.get_running_loop()
        text = await loop.run_in_executor(None, self.transcribe, audio)
        q = self.question_open
        if commands.match(text, single=True, question=q) is None and self.prefix is not None and stt.is_short(audio):
            again = await loop.run_in_executor(None, stt.with_prefix, self.transcribe, audio, self.prefix)
            if commands.match(again, single=True, question=q) is not None:
                text = again
        seconds = len(audio) / RATE
        outcome, detail = decide(wake.strip_name(text) if wake.has_name(text) else text, seconds, question=q)
        language = stt.language_of(text)
        self.host.heard(text, language, seconds, f"barge:{outcome.value}")
        if outcome is Outcome.CANCEL:
            self.stop()
            self.host.stop_request()
        elif outcome is Outcome.RESUME:
            if not text.strip():  # only a noise: speak again 1 s after it began
                wait = RESUME_AFTER_NOISE - (time.monotonic() - b.paused_wall)
                if wait > 0:
                    await asyncio.sleep(wait)
            self._resume_speech()
        elif outcome is Outcome.COMMAND:
            assert isinstance(detail, Match)
            await self._command(detail, language, seconds, route="barge")
            if detail.do in commands.QUESTION and self.speaker is not None:
                self.speaker.stop()  # answered over the question: the rest of it is not needed
                self.host.post(VoiceResumed(turn_id=self.turn_id))
            else:
                self._resume_speech()
        else:
            if self.speaker is not None:
                self.speaker.stop()
            self.host.post(VoiceResumed(turn_id=self.turn_id))
            request = self.names.correct(str(detail))
            self.host.heard(request, language, seconds, "request")
            self.host.submit(request, stt.language_of(request))

    def _resume_speech(self) -> None:
        if self.speaker is not None:
            self.speaker.resume()
        self.host.post(VoiceResumed(turn_id=self.turn_id))


def _splice(head: np.ndarray, clean: list[np.ndarray]) -> np.ndarray:
    """The phrase said over Jarvis: echo-cancelled audio until the pause (the raw mic still
    had his voice), then the raw mic, clean once he went quiet. The echo-cancelled part is
    raised to the raw level, since the filter also muffles the person."""
    tail = np.concatenate(clean) if clean else np.zeros(0, np.float32)
    h, t = rms(head), rms(tail)
    gain = min(4.0, max(1.0, t / h)) if h > 0 and t > 0 else 1.0
    return np.concatenate([head * gain, tail]).astype(np.float32)
