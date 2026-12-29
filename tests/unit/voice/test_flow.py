"""Speech queue, the voice loop, barge-in decisions, ducking, shortcuts and calibration (fakes)."""

from __future__ import annotations

import asyncio
import datetime as dt
import threading
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal

import numpy as np
import pytest

from linux_jarvis.audio import bargein, calibrate, ducking, hotkeys, mic, tts
from linux_jarvis.audio.bargein import Outcome
from linux_jarvis.audio.commands import Do, Match
from linux_jarvis.audio.names import NameCorrector
from linux_jarvis.audio.pipeline import Pipeline, State, Thresholds
from linux_jarvis.core.events import Event

RATE = mic.RATE
BLOCK = mic.BLOCK

# ------------------------------------------------------------------ speaker


class FakePlayer:
    """Plays at 20x real time; honours halt like miniaudio's stop."""

    def __init__(self) -> None:
        self.played: list[tuple[str, int]] = []
        self._halt = threading.Event()
        self.position = 0
        self.last_stop_seconds = 0.0

    def play(self, clip: tts.Clip, *, start: int = 0) -> Literal["done", "halted"]:
        self._halt.clear()
        self.position = start
        self.played.append((clip.source, start))
        step = clip.rate // 100
        while self.position < len(clip.pcm):
            if self._halt.is_set():
                return "halted"
            self.position += step
            time.sleep(0.0005)
        return "done"

    def halt(self) -> None:
        self._halt.set()


class FakeEdge:
    def __init__(self, delay: float = 0.0, fail: bool = False) -> None:
        self.delay = delay
        self.fail = fail
        self.texts: list[str] = []

    async def synth(self, text: str, language: str, *, first_timeout: float = 1.5) -> tts.Clip:
        self.texts.append(text)
        if self.delay:
            await asyncio.wait_for(asyncio.sleep(self.delay), first_timeout)
        if self.fail:
            raise ConnectionError("no audio")
        return tts.Clip(np.zeros(2400, np.int16), 24000, "edge", self.delay)


class FakeLocal:
    def __init__(self) -> None:
        self.texts: list[str] = []

    async def synth(self, text: str) -> tts.Clip:
        self.texts.append(text)
        return tts.Clip(np.zeros(2205, np.int16), 22050, "local", 0.05)


def test_split_show_keeps_shown_parts_out_of_speech() -> None:
    spoken, shown = tts.split_show("Pronto. <show>https://example.com/x</show> Mandei o link.")
    assert spoken == "Pronto. Mandei o link." and shown == ["https://example.com/x"]


def test_sentences_first_fragment_from_eight_letters() -> None:
    out = tts.sentences("Claro. Abri o editor de texto. O Sr. Silva usa a v2.1 hoje.", "pt")
    assert out[0].startswith("Claro. Abri") and "v2.1" in out[-1] and len(out) == 2
    assert tts.sentences("", "pt") == []


async def test_speaker_speaks_in_order_and_reports_speaking() -> None:
    changes: list[bool] = []
    edge = FakeEdge()
    sp = tts.Speaker(FakePlayer(), edge, None, on_speaking=changes.append)  # type: ignore[arg-type]
    sp.say("Primeira frase aqui. Segunda frase aqui. Terceira frase aqui. Quarta frase aqui.", "pt")
    await asyncio.wait_for(sp.idle(), 5)
    assert edge.texts == ["Primeira frase aqui.", "Segunda frase aqui.", "Terceira frase aqui.", "Quarta frase aqui."]
    assert changes == [True, False] and sp.stats.sources == ["edge"] * 4
    await sp.close()


async def test_speaker_synthesizes_two_ahead() -> None:
    edge = FakeEdge(delay=0.05)
    sp = tts.Speaker(FakePlayer(), edge, None)  # type: ignore[arg-type]
    sp.say("Uma frase longa. Outra frase longa. Mais uma frase. E a última frase.", "pt")
    await asyncio.sleep(0.01)
    assert len(edge.texts) == 3  # the first plus two ahead
    await asyncio.wait_for(sp.idle(), 5)
    await sp.close()


async def test_local_voice_takes_over_when_edge_is_silent_for_1_5_s() -> None:
    local = FakeLocal()
    sp = tts.Speaker(FakePlayer(), FakeEdge(delay=10), local, first_timeout=0.05)  # type: ignore[arg-type]
    t0 = time.monotonic()
    sp.say("Não consegui falar com o serviço de voz.", "pt")
    await asyncio.wait_for(sp.idle(), 5)
    assert local.texts == ["Não consegui falar com o serviço de voz."] and sp.stats.sources == ["local"]
    assert time.monotonic() - t0 < 1.0 and sp.stats.fell_back == 1
    sp.say("A próxima frase também vai local.", "pt")  # edge stays down for a while
    await asyncio.wait_for(sp.idle(), 5)
    assert sp.stats.sources == ["local", "local"]
    assert tts.FIRST_AUDIO_TIMEOUT == 1.5
    await sp.close()


async def test_without_any_voice_the_text_goes_to_a_notification() -> None:
    shown: list[str] = []

    async def notify(title: str, body: str) -> None:
        shown.append(title)

    sp = tts.Speaker(FakePlayer(), FakeEdge(fail=True), None, notify=notify)  # type: ignore[arg-type]
    sp.say("Abri o editor de texto.", "pt")
    await asyncio.wait_for(sp.idle(), 5)
    assert shown == ["Abri o editor de texto."]
    await sp.close()


async def test_stop_drops_the_queue_and_pause_resumes() -> None:
    player = FakePlayer()
    sp = tts.Speaker(player, FakeEdge(), None)  # type: ignore[arg-type]
    long_text = " ".join(f"Frase número {i} aqui." for i in range(10))
    sp.say(long_text, "pt")
    while not sp.speaking:  # noqa: ASYNC110 - the speaker exposes a flag, not an event
        await asyncio.sleep(0.001)
    sp.pause()
    await asyncio.sleep(0.02)
    assert sp.paused and len(player.played) == 1
    sp.resume()
    await asyncio.sleep(0.02)
    assert len(player.played) >= 2
    sp.stop()
    await asyncio.wait_for(sp.idle(), 2)
    assert not sp.busy and len(player.played) < 10
    await sp.close()


async def test_beep_when_the_first_sentence_is_late() -> None:
    player = FakePlayer()
    sp = tts.Speaker(player, FakeEdge(), None)  # type: ignore[arg-type]
    sp.beep_if_silent(0.02)
    await asyncio.sleep(0.1)
    assert sp.stats.beeps == 1 and player.played[0][0] == "beep"
    sp.beep_if_silent(0.05)
    sp.say("Resposta rápida aqui.", "pt")  # speech arrived first: no beep
    await asyncio.sleep(0.1)
    assert sp.stats.beeps == 1
    await sp.close()


def test_beep_clip_is_short() -> None:
    clip = tts.beep()
    assert clip.source == "beep" and len(clip.pcm) / clip.rate == pytest.approx(0.12)


async def test_edge_voice_falls_back_from_ryan_to_oliver(monkeypatch: pytest.MonkeyPatch) -> None:
    voice = tts.EdgeVoice({"pt": "pt-BR-AntonioNeural", "en": tts.RYAN})
    used: list[str] = []

    async def fake(text: str, v: str, timeout: float) -> tts.Clip:
        used.append(v)
        if v == tts.RYAN:
            raise RuntimeError("no audio")
        return tts.Clip(np.zeros(1, np.int16), 24000, "edge")

    monkeypatch.setattr(voice, "_synth", fake)
    for _ in range(4):
        await voice.synth("Hello there", "en")
    # each Ryan failure retries the sentence with Oliver; after 3 in a row English stays on Oliver
    assert used == [tts.RYAN, tts.OLIVER] * 3 + [tts.OLIVER]


async def test_a_timeout_does_not_drop_ryan(monkeypatch: pytest.MonkeyPatch) -> None:
    voice = tts.EdgeVoice({"en": tts.RYAN})

    async def slow(text: str, v: str, timeout: float) -> tts.Clip:
        raise TimeoutError

    monkeypatch.setattr(voice, "_synth", slow)
    with pytest.raises(TimeoutError):
        await voice.synth("Hello", "en")
    assert voice.voice("en") == tts.RYAN and voice.ryan_failures == 0


def test_null_player_stops_within_30_ms() -> None:
    player = tts.Player(backend="null")
    clip = tts.Clip(np.zeros(24000 * 3, np.int16), 24000, "edge")
    result: list[str] = []
    th = threading.Thread(target=lambda: result.append(player.play(clip)))
    th.start()
    time.sleep(0.2)
    player.halt()
    th.join(1)
    assert result == ["halted"] and 0 < player.last_stop_seconds < 0.03
    assert 0 < player.position < len(clip.pcm)


# ------------------------------------------------------------------ the voice loop with fakes


def phrase(code: int, seconds: float = 0.8) -> np.ndarray:
    """A fake utterance: a constant level ``code / 10`` the fake STT reads back."""
    return np.full(int(seconds * RATE), code / 10, np.float32)


def silence(seconds: float) -> np.ndarray:
    return np.zeros(int(seconds * RATE), np.float32)


TEXTS = {
    1: "Hey Jarvis.",
    2: "Abaixa o volume.",
    3: "Abre o terminal.",
    4: "Para tudo.",
    5: "Que horas são?",
    6: "Trava a tela.",
    7: "Abre o plano.",
    8: "Jarvis, abre o terminal.",
}


class FakeSpeech:
    def feed(self, block: np.ndarray) -> bool:
        return float(np.abs(block).max()) > 0.05

    def reset(self) -> None:
        pass


def fake_stt(audio: np.ndarray) -> str:
    voiced = np.abs(audio)[np.abs(audio) > 0.05]
    return TEXTS.get(round(float(voiced[-1]) * 10), "") if len(voiced) else ""


class FakeWake:
    """Scores like the real model: high while the "Hey Jarvis" level is heard."""

    def __init__(self, score: float = 0.97) -> None:
        self.value = score

    def score(self, block: np.ndarray) -> float:
        return self.value if round(float(np.abs(block).max()) * 10) == 1 else 0.0

    def reset(self) -> None:
        pass


class Host:
    def __init__(self) -> None:
        self.log: list[tuple[Any, ...]] = []
        self.is_locked = False
        self.is_quiet = False

    def submit(self, text: str, language: str) -> None:
        self.log.append(("submit", text, language))

    async def run(self, command: str, language: str) -> bool:
        self.log.append(("run", command))
        return True

    def post(self, event: Event) -> None:
        self.log.append(("post", type(event).__name__))

    def stop_request(self) -> None:
        self.log.append(("stop",))

    def notify(self, title: str, body: str) -> None:
        self.log.append(("notify", title, body))

    def heard(self, text: str, language: str, seconds: float, route: str) -> None:
        self.log.append(("heard", route))

    def wake(self, score: float, source: str) -> None:
        self.log.append(("wake", source))

    def idle(self) -> None:
        self.log.append(("idle",))

    def in_call(self) -> bool:
        return False

    def locked(self) -> bool:
        return self.is_locked

    def quiet(self) -> bool:
        return self.is_quiet

    def answer(self, said: str) -> None:
        self.log.append(("answer", said))

    def kinds(self, kind: str) -> list[tuple[Any, ...]]:
        return [e for e in self.log if e[0] == kind]


def make(host: Host, **kw: Any) -> Pipeline:
    return Pipeline(
        speech=FakeSpeech(),
        transcribe=fake_stt,
        host=host,
        clock=lambda: dt.datetime(2026, 12, 28, 15, 40),
        **kw,
    )


async def feed(p: Pipeline, *parts: np.ndarray) -> None:
    audio = np.concatenate([*parts, silence(1.2)])
    for block in mic.blocks(audio):
        p.feed(block)
        await asyncio.sleep(0)
    await p.drain()


async def test_without_the_name_nothing_happens() -> None:
    host = Host()
    p = make(host)
    await feed(p, silence(0.5), phrase(3))
    assert host.log == []


async def test_talk_makes_the_next_phrase_a_request() -> None:
    host = Host()
    p = make(host)
    p.talk()
    await feed(p, silence(0.3), phrase(3))
    assert host.kinds("submit") == [("submit", "Abre o terminal.", "pt")]
    assert host.kinds("wake") == [("wake", "talk")] and p.state is State.WORKING


async def test_name_then_direct_command_runs_without_claude() -> None:
    host = Host()
    p = make(host, wake_model=FakeWake())
    await feed(p, silence(0.3), phrase(1, 0.6), silence(0.6), phrase(2))
    assert host.kinds("run") == [("run", "wpctl set-volume @DEFAULT_AUDIO_SINK@ 10%-")]
    assert host.kinds("submit") == [] and ("heard", "command:volume_down") in host.log


async def test_unsure_score_needs_the_name_in_the_transcription() -> None:
    host = Host()
    p = make(host, wake_model=FakeWake(0.7))
    TEXTS[9] = "Hey, já vi."
    await feed(p, silence(0.3), phrase(1, 0.6), phrase(9, 0.4))
    assert ("heard", "ignored") in host.log and not host.kinds("submit")
    host2 = Host()
    p2 = make(host2, wake_model=FakeWake(0.7))
    await feed(p2, silence(0.3), phrase(1, 0.6), silence(0.6), phrase(3))
    assert host2.kinds("submit") == [("submit", "Abre o terminal.", "pt")]


async def test_open_offer_is_answered_by_voice() -> None:
    TEXTS[10] = "Pode."
    host = Host()
    p = make(host, wake_model=FakeWake())
    await feed(p, silence(0.3), phrase(1, 0.6), silence(0.6), phrase(10, 0.4))
    assert ("post", "OfferReplied") not in host.log  # no offer open: "pode" is a request
    host2 = Host()
    p2 = make(host2, wake_model=FakeWake())
    p2.offer_open = True
    await feed(p2, silence(0.3), phrase(1, 0.6), silence(0.6), phrase(10, 0.4))
    assert ("post", "OfferReplied") in host2.log and not host2.kinds("submit")
    assert p2.offer_open is False


async def test_open_question_is_answered_by_voice_while_working() -> None:
    TEXTS[11] = "Sim."
    TEXTS[12] = "Não."
    host = Host()
    p = make(host)
    p.request_started(7)
    await feed(p, silence(0.3), phrase(11, 0.4))
    assert host.kinds("answer") == [] and ("heard", "ignored") in host.log  # no question open
    p.question_open = True
    await feed(p, silence(0.3), phrase(11, 0.4), silence(0.5), phrase(12, 0.4))
    assert host.kinds("answer") == [("answer", "yes"), ("answer", "no")]
    assert host.kinds("submit") == [] and p.state is State.WORKING


async def test_while_working_only_name_and_commands_are_heard() -> None:
    host = Host()
    p = make(host)
    p.request_started(7)
    await feed(p, silence(0.3), phrase(3), silence(0.5), phrase(4))
    assert host.kinds("submit") == [] and host.kinds("stop") == [("stop",)]
    assert ("heard", "ignored") in host.log


async def test_follow_up_window_is_8_seconds() -> None:
    host = Host()
    p = make(host)
    p.request_started(1)
    p.request_done()
    assert p.state is State.FOLLOW_UP
    await feed(p, silence(2.0), phrase(3))
    assert host.kinds("submit") == [("submit", "Abre o terminal.", "pt")]
    host2 = Host()
    p2 = make(host2)
    p2.request_started(1)
    p2.request_done()
    await feed(p2, silence(8.5), phrase(3))
    assert host2.kinds("submit") == [] and p2.state is State.IDLE and ("idle",) in host2.log


async def test_locked_screen_allows_only_sound_commands() -> None:
    host = Host()
    host.is_locked = True
    p = make(host)
    p.talk()
    await feed(p, silence(0.3), phrase(6))
    assert host.kinds("run") == [] and ("heard", "ignored") in host.log
    p.talk()
    await feed(p, silence(0.3), phrase(2))
    assert host.kinds("run") == [("run", "wpctl set-volume @DEFAULT_AUDIO_SINK@ 10%-")]
    p.talk()
    await feed(p, silence(0.3), phrase(3))
    assert host.kinds("submit") == [("submit", "Abre o terminal.", "pt")]  # the service holds it
    assert ("heard", "held") in host.log and p.state is State.IDLE


async def test_time_is_answered_locally_and_in_writing_in_quiet_hours() -> None:
    host = Host()
    host.is_quiet = True
    p = make(host)
    p.talk()
    await feed(p, silence(0.3), phrase(5))
    assert host.kinds("notify") == [("notify", "São 15h40.", "")] and not host.kinds("submit")


async def test_names_from_memory_fix_the_request() -> None:
    host = Host()
    p = make(host, names=NameCorrector(["Plane"]))
    p.talk()
    await feed(p, silence(0.3), phrase(7))
    assert host.kinds("submit") == [("submit", "Abre o Plane.", "pt")]


async def test_transcript_wake_finds_the_portuguese_name() -> None:
    host = Host()
    p = make(host, transcript_wake=True)
    await feed(p, silence(0.3), phrase(8, 1.5), silence(1.0), phrase(3))
    assert host.kinds("submit") == [("submit", "abre o terminal.", "pt")]


async def test_stop_cancels_speech_and_returns_to_idle() -> None:
    host = Host()
    p = make(host)
    p.request_started(3)
    p.stop()
    assert p.state is State.IDLE


# ------------------------------------------------------------------ barge-in


@pytest.mark.parametrize(
    ("text", "seconds", "outcome"),
    [
        ("Para.", 0.7, Outcome.CANCEL),
        ("But", 0.7, Outcome.CANCEL),  # short and not understood: when in doubt, stop
        ("Cancela", 0.6, Outcome.CANCEL),
        ("Continua.", 0.8, Outcome.RESUME),
        ("", 0.5, Outcome.RESUME),  # only a noise
        ("Abaixa o volume.", 1.2, Outcome.COMMAND),
        ("Abre o terminal, por favor.", 2.0, Outcome.REQUEST),
    ],
)
def test_barge_in_decisions(text: str, seconds: float, outcome: Outcome) -> None:
    assert bargein.decide(text, seconds)[0] is outcome


def test_yes_said_over_an_open_question_answers_it() -> None:
    assert bargein.decide("Sim.", 0.5)[0] is Outcome.CANCEL  # no question: short and unclear
    outcome, m = bargein.decide("Sim.", 0.5, question=True)
    assert outcome is Outcome.COMMAND and isinstance(m, Match) and m.do is Do.ANSWER_YES


def test_barge_gate_follows_the_calibrated_echo() -> None:
    gate = bargein.Gate(echo_rms=0.01)
    assert gate.level == pytest.approx(0.03)
    assert bargein.Gate().level == bargein.GATE_FLOOR
    det = bargein.BargeDetector(FakeSpeech(), bargein.Gate(echo_rms=0.05))
    assert not det.feed(np.full(BLOCK, 0.06, np.float32))  # speech-like but under the echo gate
    assert all(det.feed(np.full(BLOCK, 0.5, np.float32)) for _ in range(8))


async def test_voice_over_jarvis_pauses_then_cancels() -> None:
    host = Host()
    sp = tts.Speaker(FakePlayer(), FakeEdge(), None)  # type: ignore[arg-type]
    det = bargein.BargeDetector(FakeSpeech(), bargein.Gate())
    p = make(host, speaker=sp, barge=det, raw_gate=bargein.Gate())  # calibrated with a headset: no echo
    p.request_started(4)
    sp.say(" ".join(f"Frase número {i} aqui." for i in range(40)), "pt", 4)
    while not sp.speaking:  # noqa: ASYNC110 - the speaker exposes a flag, not an event
        await asyncio.sleep(0.001)
    echo = silence(0.5)
    await feed(p, echo, phrase(4, 0.6))
    assert host.log[0] == ("post", "VoicePaused")
    assert ("heard", "barge:cancel") in host.log and ("stop",) in host.log
    assert not sp.busy
    await sp.close()


async def speak_over(p: Pipeline, sp: tts.Speaker, *parts: np.ndarray, aec: bool = False) -> None:
    """Feed blocks while Jarvis speaks; the raw mic also hears his voice (``ECHO``)."""
    while not sp.speaking:  # noqa: ASYNC110 - the speaker exposes a flag, not an event
        await asyncio.sleep(0.001)
    audio = np.concatenate([*parts, silence(1.2)])
    for block in mic.blocks(audio):
        echo = ECHO if sp.speaking and not sp.paused else 0.0
        p.feed(block + echo, block if aec else None)
        await asyncio.sleep(0)
    await p.drain()


ECHO = np.full(BLOCK, 0.1, np.float32)  # Jarvis heard from the speakers: voiced for FakeSpeech


class LongEdge(FakeEdge):
    async def synth(self, text: str, language: str, *, first_timeout: float = 1.5) -> tts.Clip:
        return tts.Clip(np.zeros(240000, np.int16), 24000, "edge")  # 0.5 s each on FakePlayer


def speaking_pipeline(host: Host, **kw: Any) -> tuple[Pipeline, tts.Speaker]:
    sp = tts.Speaker(FakePlayer(), LongEdge(), None)  # type: ignore[arg-type]
    p = make(host, speaker=sp, barge=bargein.BargeDetector(FakeSpeech(), bargein.Gate()), **kw)
    p.request_started(4)
    sp.say(" ".join(f"Frase número {i} aqui." for i in range(20)), "pt", 4)
    return p, sp


async def test_without_echo_cancelling_jarvis_does_not_pause_himself() -> None:
    host = Host()
    p, sp = speaking_pipeline(host)
    await speak_over(p, sp, silence(2.0))  # only his own voice from the speakers, no AEC source
    assert ("post", "VoicePaused") not in host.log and not host.kinds("stop") and not host.kinds("heard")
    await sp.close()


async def test_raw_mic_barge_in_needs_a_voice_above_the_calibrated_echo() -> None:
    host = Host()
    p, sp = speaking_pipeline(host, raw_gate=bargein.Gate(echo_rms=0.1))  # calibration measured the echo
    await speak_over(p, sp, silence(1.0))
    assert ("post", "VoicePaused") not in host.log
    await speak_over(p, sp, phrase(4, 0.6))  # "Para tudo." well above the echo (0.5 > 0.3)
    assert ("post", "VoicePaused") in host.log and ("heard", "barge:cancel") in host.log
    await sp.close()


async def test_with_echo_cancelling_the_cancelled_source_decides() -> None:
    host = Host()
    p, sp = speaking_pipeline(host)
    await speak_over(p, sp, silence(1.0), aec=True)  # the filter removed his voice
    assert ("post", "VoicePaused") not in host.log
    await speak_over(p, sp, phrase(4, 0.6), aec=True)
    assert ("post", "VoicePaused") in host.log and ("stop",) in host.log
    await sp.close()


async def test_watch_interval_outside_the_limits_changes_nothing() -> None:
    TEXTS[11] = "Olha a cada 1 segundo."
    TEXTS[12] = "Olha a cada 5 minutos."
    host = Host()
    p = make(host)
    p.talk()
    await feed(p, silence(0.3), phrase(11))
    assert ("post", "WatchIntervalChanged") not in host.log
    assert host.kinds("notify") and "10 segundos" in host.kinds("notify")[0][1]
    p.talk()
    await feed(p, silence(0.3), phrase(12))
    assert ("post", "WatchIntervalChanged") in host.log


# ------------------------------------------------------------------ player


def test_player_plays_one_clip_at_a_time_and_a_halt_while_waiting_applies() -> None:
    player = tts.Player(backend="null")
    long_clip = tts.Clip(np.zeros(24000 * 2, np.int16), 24000, "edge")
    results: list[str] = []
    first = threading.Thread(target=lambda: results.append(player.play(long_clip)))
    first.start()
    time.sleep(0.15)
    waiting = threading.Thread(target=lambda: results.append(player.play(tts.beep())))
    waiting.start()
    time.sleep(0.05)
    assert waiting.is_alive()  # the beep waits for the sentence instead of playing over it
    player.halt()  # someone talks over Jarvis: both stop
    first.join(1)
    waiting.join(1)
    assert results == ["halted", "halted"]
    assert player.play(tts.beep()) == "done" and player.first_frame_at > 0


class SilentDevice:
    """A playback device that stops calling back after the first period (sound server gone)."""

    def __init__(self, **kw: object) -> None:
        pass

    def start(self, gen: Any) -> None:
        gen.send(480)

    def stop(self) -> None:
        pass

    def close(self) -> None:
        pass


def test_player_gives_up_on_a_device_that_stops_calling_back(monkeypatch: pytest.MonkeyPatch) -> None:
    import miniaudio

    monkeypatch.setattr(miniaudio, "PlaybackDevice", SilentDevice)
    monkeypatch.setattr(tts, "DEAD_MARGIN", 0.2)
    player = tts.Player(backend="null")
    clip = tts.Clip(np.zeros(2400, np.int16), 24000, "edge")  # 0.1 s
    t0 = time.monotonic()
    assert player.play(clip) == "halted"  # not "done": the clip did not play
    assert time.monotonic() - t0 < 1.5
    results: list[str] = []
    th = threading.Thread(
        target=lambda: results.append(player.play(tts.Clip(np.zeros(240000, np.int16), 24000, "edge")))
    )
    th.start()
    time.sleep(0.1)
    player.halt()  # halt frees a play the device no longer drives
    th.join(1)
    assert results == ["halted"]
    assert player.play(tts.beep()) == "halted"  # the lock is free: the next clip is tried


def test_player_routes_speech_to_the_echo_cancel_sink() -> None:
    player = tts.Player(backend="auto")
    found: list[str] = []

    def find(sink: str) -> object | None:
        found.append(sink)
        return "device-id" if sink == mic.AEC_SINK else None

    assert player.route_to(mic.AEC_SINK, find=find) and player.sink == mic.AEC_SINK
    assert player._device_id == "device-id"
    assert not player.route_to("gone_sink", find=find) and player.sink is None
    assert player.route_to(None, find=find) and player._device_id is None
    assert found == [mic.AEC_SINK, "gone_sink"]


# ------------------------------------------------------------------ ducking


class FakeVolume:
    def __init__(self, values: list[float]) -> None:
        self.values = values


class FakeSinkInput:
    def __init__(self, index: int, app: str, level: float) -> None:
        self.index = index
        self.proplist = {"application.name": app}
        self.volume = FakeVolume([level, level])


class FakePulse:
    def __init__(self) -> None:
        self.inputs = [
            FakeSinkInput(1, "Spotify", 1.0),
            FakeSinkInput(2, "jarvis", 1.0),
            FakeSinkInput(3, "speech-dispatcher-dummy", 1.0),
        ]
        self.sets: list[tuple[int, list[float]]] = []

    async def __aenter__(self) -> FakePulse:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def sink_input_list(self) -> list[FakeSinkInput]:
        return self.inputs

    async def sink_input_volume_set(self, index: int, volume: FakeVolume) -> None:
        self.sets.append((index, volume.values))


async def test_ducking_lowers_other_apps_and_restores_exactly() -> None:
    pulse = FakePulse()
    d = ducking.Ducker(lambda: pulse, make_volume=FakeVolume)
    assert await d.duck() == 1
    assert pulse.sets == [(1, [0.3, 0.3])]
    assert await d.restore() == 1 and pulse.sets[-1] == (1, [1.0, 1.0])
    assert await d.duck(in_call=True) == 0 and len(pulse.sets) == 2


class SlowPulse(FakePulse):
    """Applies volumes, and lets other tasks run while it lists streams (two quick wakes)."""

    async def sink_input_list(self) -> list[FakeSinkInput]:
        await asyncio.sleep(0.01)
        return self.inputs

    async def sink_input_volume_set(self, index: int, volume: FakeVolume) -> None:
        await super().sink_input_volume_set(index, volume)
        for si in self.inputs:
            if si.index == index:
                si.volume = FakeVolume(list(volume.values))


async def test_two_quick_ducks_keep_the_real_volumes() -> None:
    pulse = SlowPulse()
    d = ducking.Ducker(lambda: pulse, make_volume=FakeVolume)
    await asyncio.gather(d.duck(), d.duck())
    assert d.saved == {1: [1.0, 1.0]}  # not the lowered 0.3
    await d.restore()
    assert pulse.inputs[0].volume.values == [1.0, 1.0]


async def test_volumes_left_ducked_by_a_killed_daemon_come_back(tmp_path: Path) -> None:
    store = tmp_path / "ducked.json"
    pulse = SlowPulse()
    pulse.inputs.append(FakeSinkInput(4, "Firefox", 0.8))
    await ducking.Ducker(lambda: pulse, make_volume=FakeVolume, store=store).duck()  # then killed
    assert store.exists() and pulse.inputs[0].volume.values == [0.3, 0.3]
    pulse.inputs[2:] = [FakeSinkInput(4, "Firefox", 0.5)]  # the user changed Firefox since: leave it
    fresh = ducking.Ducker(lambda: pulse, make_volume=FakeVolume, store=store)
    assert await fresh.restore_leftovers() == 1
    assert pulse.inputs[0].volume.values == [1.0, 1.0] and pulse.inputs[2].volume.values == [0.5, 0.5]
    assert not store.exists()
    assert await fresh.restore_leftovers() == 0  # nothing left: no sound-server call at all


# ------------------------------------------------------------------ shortcuts


def test_hotkeys_install_and_restore_with_a_fake_gsettings() -> None:
    store: dict[tuple[str, str], str] = {
        ("org.gnome.settings-daemon.plugins.media-keys", "custom-keybindings"): "['/x/custom0/']"
    }
    calls: list[list[str]] = []

    def run(argv: Sequence[str]) -> str:
        calls.append(list(argv))
        if argv[0] == "get":
            return store.get((argv[1], argv[2]), "@as []")
        if argv[0] == "set":
            store[(argv[1], argv[2])] = argv[3]
        if argv[0] == "reset":
            store.pop((argv[1], argv[2]), None)
        return ""

    backup = hotkeys.install(run, exe="/usr/bin/jarvis")
    assert backup == ["/x/custom0/"]
    listed = store[(hotkeys.SCHEMA, hotkeys.LIST_KEY)]
    assert "jarvis-talk" in listed and "jarvis-stop" in listed and "/x/custom0/" in listed
    talk = f"{hotkeys.ITEM_SCHEMA}:{hotkeys.BASE}/jarvis-talk/"
    assert store[(talk, "command")] == "/usr/bin/jarvis talk" and store[(talk, "binding")] == "<Super>j"
    stop = f"{hotkeys.ITEM_SCHEMA}:{hotkeys.BASE}/jarvis-stop/"
    assert store[(stop, "binding")] == "<Super><Shift>j" and store[(stop, "command")] == "/usr/bin/jarvis stop"
    assert hotkeys.installed(run)
    # the user adds a shortcut of their own after installing: uninstall must keep it
    listed_now = hotkeys._parse_list(store[(hotkeys.SCHEMA, hotkeys.LIST_KEY)])
    store[(hotkeys.SCHEMA, hotkeys.LIST_KEY)] = hotkeys._format_list([*listed_now, "/x/custom1/"])
    hotkeys.restore(run)
    assert store[(hotkeys.SCHEMA, hotkeys.LIST_KEY)] == "['/x/custom0/', '/x/custom1/']"
    assert (talk, "command") not in store and not hotkeys.installed(run)


# ------------------------------------------------------------------ calibration


class FakeIO:
    def __init__(self, calls: list[np.ndarray]) -> None:
        self.calls = list(calls)
        self.prompts: list[str] = []

    def say_and_record(self, text: str) -> tuple[np.ndarray, np.ndarray | None]:
        self.prompts.append(text)
        return np.full(RATE, 0.2, np.float32), np.full(RATE, 0.01, np.float32)

    def record(self, seconds: float) -> tuple[np.ndarray, np.ndarray | None]:
        if seconds == calibrate.SILENCE_SECONDS:
            return np.full(RATE, 0.001, np.float32), None
        return self.calls.pop(0), None

    def prompt(self, text: str) -> None:
        self.prompts.append(text)


def test_calibration_measures_echo_and_lowers_the_confirm_threshold(tmp_path: Path) -> None:
    calls = [np.full(RATE, level, np.float32) for level in (0.4, 0.45, 0.5, 0.35, 0.6)]
    io = FakeIO(calls)
    result = calibrate.run(
        io,
        lambda audio: float(audio.max()),
        texts={"echo": "echo", "call": "call", "done": "done"},
        templates_dir=tmp_path / "templates",
    )
    assert result.echo_aec_rms == pytest.approx(0.01) and result.echo_raw_rms == pytest.approx(0.2)
    assert result.call_scores == [0.4, 0.45, 0.5, 0.35, 0.6]
    assert result.confirm_threshold == pytest.approx(0.28) and result.answer_threshold == 0.95
    assert len(list((tmp_path / "templates").glob("*.wav"))) == 5
    assert io.prompts == ["echo", "call", "call", "call", "call", "call", "done"]
    path = tmp_path / "calibration.json"
    result.save(path)
    loaded = calibrate.Result.load(path)
    assert loaded is not None and loaded.confirm_threshold == result.confirm_threshold
    assert Thresholds(confirm=loaded.confirm_threshold).confirm == pytest.approx(0.28)
