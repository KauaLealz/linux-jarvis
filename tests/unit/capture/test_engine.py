"""The capture engine with a fake pulse event stream, fake parec and fake speech-to-text."""

from __future__ import annotations

import asyncio
import wave
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from linux_jarvis import errors
from linux_jarvis.audio.capture.engine import CaptureEnded, CaptureLineAdded, CaptureProblem, CaptureSilent, Engine
from linux_jarvis.audio.capture.meet import Caption
from linux_jarvis.audio.capture.pulse import Stream
from linux_jarvis.audio.capture.store import CaptureStore
from linux_jarvis.core.events import CallEnded, CallStarted, Event
from linux_jarvis.paths import Paths
from tests.unit.capture.audio import FakeParec, silence, tone


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class FakeSTT:
    """Loud chunks (the app, amplitude 8000) and quiet ones (the mic, 3000) get scripted text."""

    def __init__(self, app: list[str], mic: list[str]) -> None:
        self.app, self.mic = list(app), list(mic)
        self.calls = 0

    async def transcribe(self, pcm: bytes, *, rate: int, language: str | None = None) -> str:
        self.calls += 1
        assert rate == 16000
        peak = int(np.abs(np.frombuffer(pcm, dtype="<i2")).max())
        source = self.app if peak > 6000 else self.mic
        return source.pop(0) if source else ""


APP_PCM = tone(1.0, 8000) + silence(1.0) + tone(1.0, 8000) + silence(1.0)
MIC_PCM = silence(0.2) + tone(1.0, 3000) + silence(1.0)


class Rig:
    def __init__(self, paths: Paths, *, redact: Callable[[str], str] = lambda s: s, keep_audio: bool = False) -> None:
        self.clock = Clock()
        self.posted: list[Event] = []
        self.stt = FakeSTT(["vamos fechar o prazo na sexta", "eu fico com o relatório"], ["combinado"])
        self.procs: dict[str, FakeParec] = {}
        self.gate: asyncio.Event | None = None
        self.store = CaptureStore(paths.db_file)
        self.engine = Engine(
            self.store,
            transcriber=lambda: self.stt,
            post=self.posted.append,
            redact=redact,
            spawner=self.spawn,
            clock=self.clock,
            keep_audio=keep_audio,
            audio_dir=paths.data_dir / "captures",
        )

    async def spawn(self, argv: list[str]) -> FakeParec:
        pcm = MIC_PCM if argv[1].startswith("--device=") else APP_PCM
        proc = FakeParec(pcm, gate=self.gate)
        self.procs[argv[1]] = proc
        return proc

    def of(self, kind: type[Event]) -> list[Any]:
        return [e for e in self.posted if isinstance(e, kind)]

    async def until(self, cond: Callable[[], bool], timeout: float = 3.0) -> None:
        for _ in range(int(timeout / 0.01)):
            if cond():
                return
            await asyncio.sleep(0.01)
        raise AssertionError("condition not reached")

    def call_streams(self) -> None:
        self.engine.stream_added(Stream(1, "play", "firefox", 10, "Firefox"))
        self.engine.stream_added(Stream(2, "rec", "firefox", 10, "Firefox", source="alsa_input.mic"))


@pytest.fixture
def rig(jpaths: Paths) -> Rig:
    return Rig(jpaths)


async def test_a_call_is_noticed_recorded_and_ends_3_s_after_the_mic_is_released(rig: Rig) -> None:
    e = rig.engine
    rig.call_streams()
    assert rig.of(CallStarted) == []
    rig.clock.now += 1.3
    await e.tick()
    assert [(c.app, c.pid) for c in rig.of(CallStarted)] == [("firefox", 10)]
    assert rig.procs == {}  # nothing recorded before yes

    state = await e.start("firefox", mic=True)
    assert state.active and state.capture_id
    assert set(rig.procs) == {"--monitor-stream=1", "--device=alsa_input.mic"}
    await rig.until(lambda: len(rig.of(CaptureLineAdded)) == 3)
    speakers = sorted((x.line.speaker, x.line.text) for x in rig.of(CaptureLineAdded))
    assert speakers == [
        ("others", "eu fico com o relatório"),
        ("others", "vamos fechar o prazo na sexta"),
        ("you", "combinado"),
    ]

    e.stream_removed("rec", 2)  # the app releases the mic
    await e.tick()
    assert e.sessions
    rig.clock.now += 3.1
    await e.tick()
    assert not e.sessions  # recording stopped
    assert all(p.terminated.is_set() for p in rig.procs.values())
    await rig.until(lambda: bool(rig.of(CaptureEnded)))
    ended = rig.of(CaptureEnded)[0]
    assert (ended.reason, ended.call, ended.lines) == ("call_ended", True, 3)
    assert [c.pid for c in rig.of(CallEnded)] == [10]
    lines = rig.store.lines(state.capture_id)
    assert lines[0].text == "vamos fechar o prazo na sexta"  # in time order
    assert rig.store.conn.execute("SELECT ended FROM captures").fetchone()[0] is not None


async def test_without_a_yes_for_the_voice_only_the_app_is_recorded(rig: Rig) -> None:
    rig.call_streams()
    rig.clock.now += 1.3
    await rig.engine.tick()
    state = await rig.engine.start("firefox", mic=False)
    assert set(rig.procs) == {"--monitor-stream=1"}
    assert "not recorded" in state.note


async def test_meet_lines_take_caption_names_or_none(rig: Rig) -> None:
    rig.gate = asyncio.Event()
    rig.call_streams()
    rig.clock.now += 1.3
    await rig.engine.tick()
    await rig.engine.start("firefox", mic=True)
    rig.engine.set_meet("firefox", True)
    rig.engine.add_captions("firefox", [Caption("Ana Souza", "vamos fechar o prazo na sexta")], rig.clock.now)
    rig.gate.set()
    await rig.until(lambda: len(rig.of(CaptureLineAdded)) == 3)
    named = {x.line.text: x.line.speaker for x in rig.of(CaptureLineAdded)}
    assert named == {
        "vamos fechar o prazo na sexta": "Ana Souza",
        "eu fico com o relatório": None,  # no caption: no name, never guessed
        "combinado": "you",
    }


async def test_mute_follows_the_meet_button(rig: Rig) -> None:
    rig.gate = asyncio.Event()
    rig.call_streams()
    rig.clock.now += 1.3
    await rig.engine.tick()
    await rig.engine.start("firefox", mic=True)
    rig.engine.set_muted("firefox", True)
    rig.gate.set()
    await rig.until(lambda: len(rig.of(CaptureLineAdded)) == 2)
    await asyncio.sleep(0.05)
    assert {x.line.speaker for x in rig.of(CaptureLineAdded)} == {"others"}


async def test_a_video_stops_3_s_after_its_sound_ends(rig: Rig) -> None:
    e = rig.engine
    e.stream_added(Stream(5, "play", "com.spotify.Client", 20, "Spotify"))
    assert await e.resolve_app(None) == "com.spotify.Client"
    assert await e.resolve_app("spotify") == "com.spotify.Client"
    state = await e.start("com.spotify.Client")
    assert state.active and set(rig.procs) == {"--monitor-stream=5"}
    await rig.until(lambda: len(rig.of(CaptureLineAdded)) == 2)
    assert {x.line.speaker for x in rig.of(CaptureLineAdded)} == {"others"}
    e.stream_removed("play", 5)
    await e.tick()
    rig.clock.now += 2.9
    await e.tick()
    assert e.sessions
    rig.clock.now += 0.2
    await e.tick()
    await rig.until(lambda: bool(rig.of(CaptureEnded)))
    assert rig.of(CaptureEnded)[0].reason == "sound_ended"
    after = e.read(None)
    assert not after.active and len(after.lines) == 2  # the transcript of the last capture


async def test_user_stop_is_immediate(rig: Rig) -> None:
    rig.engine.stream_added(Stream(5, "play", "vlc", 20, "VLC"))
    await rig.engine.start("vlc")
    state = await rig.engine.stop(None)
    assert not state.active and not rig.engine.sessions
    assert all(p.terminated.is_set() for p in rig.procs.values())
    await rig.until(lambda: bool(rig.of(CaptureEnded)))
    assert rig.of(CaptureEnded)[0].reason == "user"


async def test_two_minutes_of_silence_ask_once(rig: Rig) -> None:
    rig.engine.stream_added(Stream(5, "play", "vlc", 20, "VLC"))
    await rig.engine.start("vlc")
    await rig.until(lambda: len(rig.of(CaptureLineAdded)) == 2)  # speech ends ~3 s into the track
    rig.clock.now += 119
    await rig.engine.tick()
    assert rig.of(CaptureSilent) == []
    rig.clock.now += 5
    await rig.engine.tick()
    await rig.engine.tick()
    assert len(rig.of(CaptureSilent)) == 1
    rig.engine.reset_silence("vlc")
    await rig.engine.tick()
    assert len(rig.of(CaptureSilent)) == 1


async def test_errors_say_what_and_how_to_fix(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(errors.JarvisError) as exc:
        await rig.engine.start("zoom")
    assert exc.value.code == "not_playing" and exc.value.fix
    rig.engine.stream_added(Stream(5, "play", "vlc", 20, "VLC"))

    def no_stt() -> Any:
        raise errors.JarvisError("Speech-to-text is not ready", "Run jarvis doctor", code="stt_missing")

    rig.engine.transcriber = no_stt
    with pytest.raises(errors.JarvisError) as exc:
        await rig.engine.start("vlc")
    assert exc.value.code == "stt_missing"
    assert rig.store.conn.execute("SELECT COUNT(*) FROM captures").fetchone()[0] == 0


async def test_parec_missing(jpaths: Paths, monkeypatch: pytest.MonkeyPatch) -> None:
    from linux_jarvis.audio.capture import engine as engine_mod

    monkeypatch.setattr(engine_mod.shutil, "which", lambda _name: None)
    e = Engine(CaptureStore(jpaths.db_file), transcriber=lambda: FakeSTT([], []), post=lambda _e: None, redact=str)
    e.stream_added(Stream(5, "play", "vlc", 20, "VLC"))
    with pytest.raises(errors.JarvisError) as exc:
        await e.start("vlc")
    assert exc.value.code == "parec_missing" and "pulseaudio-utils" in exc.value.fix


async def test_secret_filter_fails_closed(jpaths: Paths) -> None:
    def broken(_text: str) -> str:
        raise errors.not_built("feature.secrets")

    rig = Rig(jpaths, redact=broken)
    rig.engine.stream_added(Stream(5, "play", "vlc", 20, "VLC"))
    state = await rig.engine.start("vlc")
    await rig.until(lambda: rig.stt.calls >= 2)
    await asyncio.sleep(0.05)
    assert rig.of(CaptureLineAdded) == [] and len(rig.of(CaptureProblem)) == 1
    assert rig.store.lines(state.capture_id or 0) == []


async def test_audio_is_deleted_unless_kept(jpaths: Paths) -> None:
    for keep in (False, True):
        rig = Rig(jpaths, keep_audio=keep)
        rig.engine.stream_added(Stream(5, "play", "vlc", 20, "VLC"))
        state = await rig.engine.start("vlc")
        await rig.until(lambda r=rig: len(r.of(CaptureLineAdded)) == 2)
        await rig.engine.stop(None)
        await rig.until(lambda r=rig: bool(r.of(CaptureEnded)))
        path = Path(jpaths.data_dir / "captures" / f"{state.capture_id}-1.wav")
        check_wav(path, keep)


def check_wav(path: Path, keep: bool) -> None:
    assert path.exists() is keep
    if keep:
        with wave.open(str(path)) as w:
            assert (w.getframerate(), w.getnchannels(), w.getnframes()) == (16000, 1, len(APP_PCM) // 2)
        assert (path.stat().st_mode & 0o777) == 0o600


async def test_a_parec_that_ends_at_once_fails_the_start_and_is_not_restarted(jpaths: Paths) -> None:
    spawned: list[list[str]] = []
    posted: list[Event] = []

    async def dying(argv: list[str]) -> FakeParec:
        spawned.append(argv)
        return FakeParec(b"", eof=True)  # parec exits before any sound (stream error)

    e = Engine(CaptureStore(jpaths.db_file), transcriber=lambda: FakeSTT([], []), post=posted.append, redact=str)
    e.spawner = dying
    e.stream_added(Stream(5, "play", "vlc", 20, "VLC"))
    with pytest.raises(errors.JarvisError) as exc:
        await e.start("vlc")
    assert exc.value.code == "track_failed" and exc.value.fix
    for _ in range(8):  # two seconds of ticks: never spawned again
        await e.tick()
    assert len(spawned) == 1 and not e.sessions
    await asyncio.sleep(0.05)
    ended = [x for x in posted if isinstance(x, CaptureEnded)]
    assert ended and ended[0].reason == "error"
    assert e.store.conn.execute("SELECT ended FROM captures").fetchone()[0] is not None


async def test_when_every_recorder_dies_mid_session_it_ends_and_says_so(rig: Rig) -> None:
    rig.engine.stream_added(Stream(5, "play", "vlc", 20, "VLC"))
    await rig.engine.start("vlc")
    rig.procs["--monitor-stream=5"].terminated.set()  # parec ends on its own after some sound
    await rig.until(lambda: not rig.engine.sessions["vlc"].tracks)
    await rig.engine.tick()
    assert len(rig.procs) == 1  # not started again for the same stream
    rig.clock.now += 3.1
    await rig.engine.tick()
    assert not rig.engine.sessions
    assert any("Nothing of vlc" in p.what for p in rig.of(CaptureProblem))


async def test_muted_at_start_never_records_the_user(rig: Rig) -> None:
    rig.call_streams()
    rig.clock.now += 1.3
    await rig.engine.tick()
    await rig.engine.start("firefox", mic=True, title="Meet - abc", muted=True, meet=True)
    assert rig.engine.sessions["firefox"].tracks["mic"].muted
    await rig.until(lambda: len(rig.of(CaptureLineAdded)) == 2)
    await asyncio.sleep(0.05)
    assert all(x.line.speaker != "you" for x in rig.of(CaptureLineAdded))


async def test_a_browser_call_with_another_tab_playing_warns(rig: Rig) -> None:
    rig.call_streams()
    rig.engine.stream_added(Stream(3, "play", "firefox", 10, "Firefox"))  # a video in another tab
    rig.clock.now += 1.3
    await rig.engine.tick()
    state = await rig.engine.start("firefox", mic=False)
    assert "Another firefox tab is playing sound" in state.note
    await rig.engine.tick()
    assert len([p for p in rig.of(CaptureProblem) if "tab" in p.what]) == 1  # once
