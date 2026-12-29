"""The capture engine (K20, K21): streams, call detection, sessions, tracks, transcript.

Runs on one asyncio loop (the daemon's audio thread). It never asks the user anything:
it posts events (``CallStarted``, ``CaptureEnded``, ``CaptureSilent``...) and the service
on the core loop does the asking, the summary and the saving.
"""

from __future__ import annotations

import asyncio
import collections
import contextlib
import logging
import os
import shutil
import sqlite3
import time
import wave
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from linux_jarvis import errors
from linux_jarvis.audio.api import ListenState, Transcriber, TranscriptLine
from linux_jarvis.audio.capture import texts  # noqa: F401 - registers the strings
from linux_jarvis.audio.capture.detect import CallDetector
from linux_jarvis.audio.capture.meet import Caption, CaptionBook, is_browser, is_chrome
from linux_jarvis.audio.capture.pulse import Kind, Stream
from linux_jarvis.audio.capture.store import CaptureStore
from linux_jarvis.audio.capture.track import (
    RATE,
    Chunk,
    Spawner,
    Track,
    parec_missing,
    parec_source,
    parec_stream,
    spawn,
)
from linux_jarvis.core.events import CallEnded, CallStarted, Event
from linux_jarvis.i18n import t

log = logging.getLogger(__name__)

STOP_GRACE_S = 3.0  # stop 3 s after the app releases the mic or its sound ends (O3)
SILENCE_ASK_S = 120.0  # two minutes of silence: ask if it ended
TICK_S = 0.25
DRAIN_S = 20.0  # at most this for the last chunks: 5 s tracks + 20 s + summary stays in 1 min (O5)
RECENT = 2000  # lines kept in memory per session


# --------------------------------------------------------------------------- events
# Capture-internal events (subclasses of Event in this module, as core/events.py asks).


@dataclass(frozen=True, kw_only=True)
class CaptureLineAdded(Event):
    capture_id: int
    app: str
    line: TranscriptLine


@dataclass(frozen=True, kw_only=True)
class CaptureEnded(Event):
    capture_id: int
    app: str
    title: str
    call: bool
    reason: str  # "user", "call_ended", "sound_ended", "silence", "shutdown", "error"
    lines: int
    started: float
    stopped_mono: float = 0.0  # time.monotonic() when recording stopped: the 1 min budget (O5)


@dataclass(frozen=True, kw_only=True)
class CaptureSilent(Event):
    capture_id: int
    app: str


@dataclass(frozen=True, kw_only=True)
class CaptureProblem(Event):
    capture_id: int
    app: str
    what: str
    fix: str


def stt_missing() -> errors.JarvisError:
    return errors.JarvisError(t("capture.stt.what"), t("capture.stt.fix"), code="stt_missing")


# --------------------------------------------------------------------------- session


@dataclass
class Session:
    id: int
    app: str
    title: str
    call: bool
    process: str | None
    started: float
    mic: bool  # record the user's mic too (calls only; asked when the mute button is unknown)
    meet: bool = False
    muted: bool | None = None
    note: str = ""
    tracks: dict[str, Track] = field(default_factory=dict)
    tasks: dict[str, asyncio.Task[None]] = field(default_factory=dict)
    captions: CaptionBook = field(default_factory=CaptionBook)
    play_gone: float | None = None
    rec_gone: float | None = None
    last_voice: float = 0.0
    silence_asked: bool = False
    recent: collections.deque[TranscriptLine] = field(default_factory=lambda: collections.deque(maxlen=RECENT))
    count: int = 0
    pending: int = 0
    storing: bool = True
    problems: set[str] = field(default_factory=set)
    ending: bool = False
    kept: list[bytes] = field(default_factory=list)
    drained: asyncio.Event = field(default_factory=asyncio.Event)
    #: recorders that ended while the session went on ("play:<index>", "mic:<source>"):
    #: never started again for the same stream, so a failing parec does not loop.
    dead: set[str] = field(default_factory=set)
    failed: list[errors.JarvisError] = field(default_factory=list)
    idle_since: float | None = None
    tabs_warned: bool = False
    stopped_mono: float = 0.0

    def owns(self, s: Stream) -> bool:
        # shortcut: a call takes every stream of the calling process, so in Firefox another
        # tab playing sound gets in too; capture warns when the process plays more than one
        # sound (_check_tabs). Evolve to per-tab streams once the property that tells
        # Firefox tabs apart is measured (requests/capture.md).
        return s.process == self.process if self.call and self.process else s.app == self.app


class Engine:
    def __init__(
        self,
        store: CaptureStore,
        *,
        transcriber: Callable[[], Transcriber],
        post: Callable[[Event], None],
        redact: Callable[[str], str],
        spawner: Spawner = spawn,
        clock: Callable[[], float] = time.time,
        keep_audio: bool = False,
        audio_dir: Path | None = None,
        language: str | None = None,
    ) -> None:
        self.store = store
        self.transcriber = transcriber
        self.post = post
        self.redact = redact
        self.spawner = spawner
        self.clock = clock
        self.keep_audio = keep_audio
        self.audio_dir = audio_dir
        self.language = language
        self.streams: dict[tuple[Kind, int], Stream] = {}
        self.detector = CallDetector()
        self.sessions: dict[str, Session] = {}
        self.last_ended: Session | None = None
        #: (app, call, started) of active sessions; read by status() from another thread.
        self.public: tuple[tuple[str, bool, float], ...] = ()
        self._queue: asyncio.Queue[tuple[Session, bool, Chunk]] | None = None
        self._worker: asyncio.Task[None] | None = None
        self._finals: set[asyncio.Task[None]] = set()

    # ------------------------------------------------------------------ streams

    def stream_added(self, stream: Stream) -> None:
        self.streams[(stream.kind, stream.index)] = stream
        self._sync()

    def stream_removed(self, kind: Kind, index: int) -> None:
        self.streams.pop((kind, index), None)
        self._sync()

    def _sync(self) -> None:
        for change in self.detector.update(self.streams.values(), self.clock()):
            event = CallStarted if change.started else CallEnded
            self.post(event(app=change.app, pid=change.pid))
        for session in list(self.sessions.values()):
            self._attach(session)

    def in_call(self, app: str) -> bool:
        return any(s.app == app and self.detector.in_call(s.process) for s in self.streams.values())

    async def resolve_app(self, app: str | None) -> str | None:
        """The desktop id of ``app`` among the streams; None = the app playing now."""
        plays = sorted((s for s in self.streams.values() if s.kind == "play"), key=lambda s: s.index)
        if not app:
            live = [s for s in plays if not s.corked] or plays
            calls = [s for s in live if self.detector.in_call(s.process)]
            return (calls or live)[-1].app if live else None
        wanted = app.strip().lower()
        for test in (
            lambda s: s.app.lower() == wanted,
            lambda s: wanted in s.app.lower() or wanted in s.name.lower(),
        ):
            hit = [s for s in plays if test(s)]
            if hit:
                return hit[-1].app
        return app.strip()

    # ------------------------------------------------------------------ start/stop

    async def start(
        self, app: str, *, mic: bool = False, title: str = "", muted: bool | None = None, meet: bool = False
    ) -> ListenState:
        if app in self.sessions:
            return self.state(self.sessions[app])
        plays = [s for s in self.streams.values() if s.kind == "play" and s.app == app]
        if not plays:
            raise errors.JarvisError(
                t("capture.not_playing.what", app=app), t("capture.not_playing.fix"), code="not_playing"
            )
        if self.spawner is spawn and shutil.which("parec") is None:
            raise parec_missing()
        self.transcriber()  # raises when speech-to-text is not ready
        self._ensure_worker()
        call = self.in_call(app)
        process = next((s.process for s in plays if self.detector.in_call(s.process)), plays[0].process)
        started = self.clock()
        name = title or plays[0].name
        capture_id = self.store.open_capture(app, name, started)
        session = Session(
            capture_id, app, name, call, process, started, mic=call and mic, meet=meet, muted=muted, last_voice=started
        )
        if call and is_chrome(app):
            session.note = t("capture.chrome")
        if call and not session.mic:
            session.note = " ".join(filter(None, (session.note, t("capture.no_mic"))))
        self.sessions[app] = session
        self._attach(session)
        self._check_tabs(session)
        self._publish()
        await asyncio.sleep(0.05)  # let the recorders start, so a missing parec shows now
        if session.failed and not session.tracks:  # every recorder already failed
            await self._end(session, "error")
            raise session.failed[0]
        return self.state(session)

    async def stop(self, app: str | None, reason: str = "user") -> ListenState:
        targets = [s for s in self.sessions.values() if not app or app.lower() in s.app.lower()]
        last: ListenState = ListenState(False)
        for session in targets:
            await self._end(session, reason)
            last = ListenState(False, session.app, session.id, tuple(list(session.recent)[-20:]), session.note)
        return last

    async def stop_all(self, reason: str = "shutdown") -> None:
        for session in list(self.sessions.values()):
            await self._end(session, reason)
        if self._finals:
            await asyncio.wait(self._finals, timeout=DRAIN_S)
        if self._worker is not None:
            self._worker.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._worker

    def state(self, session: Session, last: int = 20) -> ListenState:
        lines = tuple(list(session.recent)[-last:]) if last else ()
        return ListenState(not session.ending, session.app, session.id, lines, session.note)

    def read(self, app: str | None, last: int = 20) -> ListenState:
        session = self.sessions.get(app or "") or next(
            (s for s in self.sessions.values() if not app or app.lower() in s.app.lower()), None
        )
        if session is not None:
            return self.state(session, last)
        if self.last_ended is not None and (not app or app.lower() in self.last_ended.app.lower()):
            ended = self.last_ended
            return ListenState(False, ended.app, ended.id, tuple(self.transcript(ended.id)[-last:]), ended.note)
        return ListenState(False)

    # ------------------------------------------------------------------ live inputs

    def set_meet(self, app: str, on: bool) -> None:
        if app in self.sessions:
            self.sessions[app].meet = on

    def set_muted(self, app: str, muted: bool | None) -> None:
        session = self.sessions.get(app)
        if session is None:
            return
        session.muted = muted
        if "mic" in session.tracks:
            session.tracks["mic"].muted = muted is True

    def add_captions(self, app: str, captions: list[Caption], now: float) -> None:
        if app in self.sessions:
            self.sessions[app].captions.add(captions, now)

    def reset_silence(self, app: str) -> None:
        if app in self.sessions:
            session = self.sessions[app]
            session.silence_asked = False
            session.last_voice = self.clock()

    def transcript(self, capture_id: int) -> list[TranscriptLine]:
        for session in [*self.sessions.values(), self.last_ended]:
            if session is not None and session.id == capture_id and not session.storing:
                return sorted(session.recent, key=lambda line: line.at)
        try:
            return self.store.lines(capture_id)
        except sqlite3.Error:
            return []

    def mark_saved(self, capture_id: int, where: str) -> None:
        self.store.mark_saved(capture_id, where)

    def purge(self) -> int:
        return self.store.purge(self.clock())

    # ------------------------------------------------------------------ loop

    async def run(self) -> None:
        while True:
            await asyncio.sleep(TICK_S)
            try:
                await self.tick()
            except Exception:
                log.exception("capture tick failed")

    async def tick(self) -> None:
        self._sync()
        now = self.clock()
        for session in list(self.sessions.values()):
            if session.ending:
                continue
            owned = [s for s in self.streams.values() if session.owns(s)]
            playing = any(s.kind == "play" for s in owned)
            recording = any(s.kind == "rec" for s in owned)
            session.play_gone = None if playing else (session.play_gone or now)
            session.rec_gone = None if recording else (session.rec_gone or now)
            for key, track in list(session.tracks.items()):
                if key.startswith("play:") and ("play", int(key[5:])) not in self.streams:
                    track.stop()  # its stream is gone; dont-reconnect should have ended parec already
            self._check_tabs(session)
            plays = [f"play:{s.index}" in session.dead for s in owned if s.kind == "play"]
            if not plays or not all(plays):
                session.idle_since = None
            else:  # the app still plays sound, but every recorder of it ended or failed
                session.idle_since = session.idle_since or now
                if now - session.idle_since >= STOP_GRACE_S:
                    if not session.failed:
                        self._problem(
                            session,
                            errors.JarvisError(
                                t("capture.nothing_records.what", app=session.app), t("capture.nothing_records.fix")
                            ),
                        )
                    await self._end(session, "error")
                    continue
            voice = [tr.chunker.last_voice for tr in session.tracks.values() if tr.chunker.last_voice]
            if voice and max(voice) > session.last_voice:
                session.last_voice = max(voice)
                session.silence_asked = False
            if session.call and session.rec_gone is not None and now - session.rec_gone >= STOP_GRACE_S:
                await self._end(session, "call_ended")
            elif not session.call and session.play_gone is not None and now - session.play_gone >= STOP_GRACE_S:
                await self._end(session, "sound_ended")
            elif now - session.last_voice >= SILENCE_ASK_S and not session.silence_asked:
                session.silence_asked = True
                self.post(CaptureSilent(capture_id=session.id, app=session.app))

    # ------------------------------------------------------------------ internals

    def _ensure_worker(self) -> None:
        if self._queue is None:
            self._queue = asyncio.Queue()
        if self._worker is None or self._worker.done():
            self._worker = asyncio.ensure_future(self._transcribe_loop())

    def _attach(self, session: Session) -> None:
        if session.ending:
            return
        owned = [s for s in self.streams.values() if session.owns(s)]
        for s in owned:
            if s.kind == "play":
                self._add_track(session, f"play:{s.index}", parec_stream(s.index), you=False)
        rec = next((s for s in owned if s.kind == "rec" and s.source), None)
        if session.call and session.mic and rec is not None and rec.source:
            self._add_track(session, "mic", parec_source(rec.source), you=True, ident=f"mic:{rec.source}")
            if "mic" in session.tracks:
                session.tracks["mic"].muted = session.muted is True

    def _check_tabs(self, session: Session) -> None:
        """Firefox keeps each tab's sound apart, but a call takes the whole process: warn once
        when it plays more than one sound (Chrome is warned before starting)."""
        if session.tabs_warned or not session.call or not is_browser(session.app) or is_chrome(session.app):
            return
        plays = [s for s in self.streams.values() if s.kind == "play" and session.owns(s)]
        if len(plays) > 1:
            session.tabs_warned = True
            what = t("capture.other_tabs", app=session.app)
            session.note = " ".join(filter(None, (session.note, what)))
            self.post(CaptureProblem(capture_id=session.id, app=session.app, what=what, fix=""))

    def _add_track(self, session: Session, key: str, argv: list[str], *, you: bool, ident: str = "") -> None:
        ident = ident or key
        if key in session.tracks or ident in session.dead:
            return
        track = Track(
            key,
            argv,
            started_at=self.clock(),
            on_chunk=lambda tr, chunk: self._on_chunk(session, tr, chunk),
            spawner=self.spawner,
            keep_audio=self.keep_audio,
            you=you,
            app=session.app,
        )
        session.tracks[key] = track
        task = asyncio.ensure_future(track.run())
        session.tasks[key] = task
        task.add_done_callback(lambda _t: self._track_done(session, track, ident))

    def _track_done(self, session: Session, track: Track, ident: str) -> None:
        if track.kept:
            session.kept.append(bytes(track.kept))
        if track.error is not None:
            session.failed.append(track.error)
            self._problem(session, track.error)
        if not session.ending:
            # A new stream of the app gets a new track; this one is never started again.
            session.dead.add(ident)
            session.tracks.pop(track.key, None)
            session.tasks.pop(track.key, None)

    def _on_chunk(self, session: Session, track: Track, chunk: Chunk) -> None:
        assert self._queue is not None
        session.pending += 1
        session.drained.clear()
        self._queue.put_nowait((session, track.you, chunk))

    async def _transcribe_loop(self) -> None:
        assert self._queue is not None
        while True:
            session, you, chunk = await self._queue.get()
            try:
                text = (await self.transcriber().transcribe(chunk.pcm, rate=RATE, language=self.language)).strip()
                if text:
                    self._add_line(session, chunk, text, you)
            except errors.JarvisError as exc:
                self._problem(session, exc)
            except Exception:
                log.exception("transcription failed")
            finally:
                session.pending -= 1
                if session.pending <= 0:
                    session.drained.set()

    def _add_line(self, session: Session, chunk: Chunk, text: str, you: bool) -> None:
        if you:
            speaker: str | None = "you"
        elif session.meet:
            speaker = session.captions.name_for(text, chunk.start, chunk.end)  # no match: no name
        else:
            speaker = "others"
        try:
            text = self.redact(text)
        except errors.JarvisError as exc:  # the secret filter fails closed: nothing unfiltered leaves
            self._problem(session, exc)
            return
        line = TranscriptLine(chunk.start, text, speaker)
        if session.storing:
            try:
                self.store.add_line(session.id, line)
            except sqlite3.Error as exc:
                session.storing = False
                self._problem(
                    session, errors.JarvisError(t("capture.disk.what", detail=str(exc)), t("capture.disk.fix"))
                )
        session.recent.append(line)
        session.count += 1
        self.post(CaptureLineAdded(capture_id=session.id, app=session.app, line=line))

    def _problem(self, session: Session, exc: errors.JarvisError) -> None:
        if exc.what in session.problems:
            return
        session.problems.add(exc.what)
        session.note = " ".join(filter(None, (session.note, exc.what)))
        self.post(CaptureProblem(capture_id=session.id, app=session.app, what=exc.what, fix=exc.fix))

    async def _end(self, session: Session, reason: str) -> None:
        if session.ending:
            return
        session.ending = True
        session.stopped_mono = time.monotonic()
        for track in session.tracks.values():
            track.stop()  # recording stops now; the rest only finishes the transcript
        self.sessions.pop(session.app, None)
        self._publish()
        task = asyncio.ensure_future(self._finish(session, reason))
        self._finals.add(task)
        task.add_done_callback(self._finals.discard)

    async def _finish(self, session: Session, reason: str) -> None:
        if session.tasks:
            await asyncio.wait(list(session.tasks.values()), timeout=5)
        if session.pending > 0:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(session.drained.wait(), DRAIN_S)
        ended = self.clock()
        with contextlib.suppress(sqlite3.Error):
            self.store.close_capture(session.id, ended)
        self._keep_audio(session)
        session.kept.clear()  # audio is deleted at the end unless the user keeps it
        self.last_ended = session
        self.post(
            CaptureEnded(
                capture_id=session.id,
                app=session.app,
                title=session.title,
                call=session.call,
                reason=reason,
                lines=session.count,
                started=session.started,
                stopped_mono=session.stopped_mono,
            )
        )

    def _keep_audio(self, session: Session) -> None:
        if not (self.keep_audio and session.kept and self.audio_dir):
            return
        self.audio_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        for n, pcm in enumerate(session.kept, 1):
            path = self.audio_dir / f"{session.id}-{n}.wav"
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "wb") as fh, wave.open(fh, "wb") as wav:
                wav.setnchannels(1)
                wav.setsampwidth(2)
                wav.setframerate(RATE)
                wav.writeframes(pcm)

    def _publish(self) -> None:
        self.public = tuple((s.app, s.call, s.started) for s in self.sessions.values())
