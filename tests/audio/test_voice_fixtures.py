"""The voice pipeline on recordings with the real models (no microphone, no speakers).

Needs the models (``JARVIS_RESEARCH_CACHE``, default ~/.cache/jarvis-research-da) and the
recordings from ``tests/audio/make_fixtures.py``; skipped otherwise. Real edge-tts runs
only with ``JARVIS_TEST_NETWORK=1`` (the text goes to Microsoft, as in the product).
"""

from __future__ import annotations

import asyncio
import os
import time
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from linux_jarvis.audio import bargein, mic, models, phonetic, stt, tts, vad, wake
from linux_jarvis.audio.pipeline import Pipeline
from linux_jarvis.core.events import Event
from tests.audio.make_fixtures import CACHE, fixtures_dir

pytestmark = pytest.mark.audio

RATE = mic.RATE
FIX = fixtures_dir()

if not (CACHE / "models" / "silero_vad.onnx").exists() or not (FIX / "hey_jarvis_guy.wav").exists():
    pytest.skip(
        "voice models or fixture recordings missing (run tests/audio/make_fixtures.py)", allow_module_level=True
    )


@pytest.fixture(scope="module")
def models_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    d = tmp_path_factory.mktemp("models")
    models.link_from(CACHE, d)
    return d


@pytest.fixture(scope="module")
def transcriber(models_dir: Path) -> stt.Transcriber:
    return stt.Transcriber(models_dir / models.PARAKEET_DIR)


def detector(models_dir: Path) -> vad.SpeechDetector:
    return vad.SpeechDetector(models_dir / "silero_vad.onnx")


def wav(name: str) -> np.ndarray:
    return mic.read_wav(FIX / f"{name}.wav")


def test_model_files_match_their_sha256(models_dir: Path) -> None:
    checks = models.verify(models_dir)
    assert not models.missing_required(checks), [c.file.path for c in checks if not c.ok]
    assert all(c.ok for c in checks)  # the local voice too


def max_score(w: wake.WakeModels, audio: np.ndarray) -> float:
    w.reset()
    return max(w.score(b) for b in mic.blocks(audio))


def test_wake_word_on_hey_jarvis_needs_and_gets_the_transcription(
    models_dir: Path, transcriber: stt.Transcriber
) -> None:
    w = wake.WakeModels([models_dir / models.WAKE_DIR / "hey_jarvis.onnx"])
    score = max_score(w, wav("hey_jarvis_guy"))
    # Synthetic voices score far below real ones (research: 0.53): the 0.5-0.95 band applies.
    assert wake.verdict(score) is wake.Verdict.CONFIRM, score
    text = transcriber(wav("hey_jarvis_guy"))
    assert wake.has_name(text), text
    assert max_score(w, wav("long_pt")) < wake.CONFIRM  # the English model does not fire on Portuguese
    assert max_score(w, wav("noise_only")) < 0.05


def voice_bounds(audio: np.ndarray, level: float = 0.02) -> tuple[float, float]:
    idx = np.flatnonzero(np.abs(audio) > level)
    return idx[0] / RATE, idx[-1] / RATE


def test_end_of_speech_comes_0_4_s_after_a_command(models_dir: Path) -> None:
    audio = wav("abaixa_volume")
    det, ep = detector(models_dir), vad.Endpointer()
    now, end_at = 0, None
    for block in mic.blocks(audio):
        now += mic.BLOCK
        for mark in ep.update(det.feed(block), now):
            if mark.kind is vad.Kind.END:
                end_at = now / RATE
    _, voice_end = voice_bounds(audio)
    assert end_at is not None
    assert 0.3 <= end_at - voice_end <= 0.6, end_at - voice_end


def test_transcription_of_a_sentence(transcriber: stt.Transcriber) -> None:
    text = transcriber(wav("long_pt"))
    assert text == "Jarvis, abre o editor de texto e escreve uma lista de compras."


def test_prefix_retry_keeps_short_portuguese(transcriber: stt.Transcriber) -> None:
    audio = wav("pausa")
    a, b = voice_bounds(audio)
    cut = audio[int(max(0, a - 0.05) * RATE) : int((b + 0.05) * RATE)]  # cut tight, like the VAD
    again = stt.with_prefix(transcriber, cut, stt.load_prefix())
    assert phonetic.plain(again) == "pausa", again


class Host:
    def __init__(self) -> None:
        self.log: list[tuple[Any, ...]] = []

    def submit(self, text: str, language: str) -> None:
        self.log.append(("submit", text, language))

    async def run(self, command: str, language: str) -> bool:
        self.log.append(("run", command, time.monotonic()))
        return True

    def post(self, event: Event) -> None:
        self.log.append(("post", type(event).__name__))

    def stop_request(self) -> None:
        self.log.append(("stop",))

    def notify(self, title: str, body: str) -> None:
        self.log.append(("notify", title))

    def heard(self, text: str, language: str, seconds: float, route: str) -> None:
        self.log.append(("heard", text, route))

    def wake(self, score: float, source: str) -> None:
        self.log.append(("wake", round(score, 3), source))

    def idle(self) -> None:
        self.log.append(("idle",))

    def in_call(self) -> bool:
        return False

    def locked(self) -> bool:
        return False

    def quiet(self) -> bool:
        return False

    def answer(self, said: str) -> None:
        self.log.append(("answer", said))

    def kinds(self, kind: str) -> list[tuple[Any, ...]]:
        return [e for e in self.log if e[0] == kind]


def pipeline(models_dir: Path, transcriber: stt.Transcriber, host: Host, **kw: Any) -> Pipeline:
    return Pipeline(
        speech=detector(models_dir),
        transcribe=transcriber,
        host=host,
        wake_model=wake.WakeModels([models_dir / models.WAKE_DIR / "hey_jarvis.onnx"]),
        prefix=stt.load_prefix(),
        **kw,
    )


async def play(p: Pipeline, audio: np.ndarray, *, realtime: bool = False) -> None:
    audio = np.concatenate([audio, np.zeros(2 * RATE, np.float32)])
    for block in mic.blocks(audio):
        p.feed(block)
        await asyncio.sleep(mic.BLOCK_SECONDS if realtime else 0)
    await p.drain()


async def test_hey_jarvis_abaixa_o_volume_runs_wpctl_without_claude(
    models_dir: Path, transcriber: stt.Transcriber
) -> None:
    host = Host()
    p = pipeline(models_dir, transcriber, host)
    await play(p, wav("hey_jarvis_abaixa_volume"))
    runs = host.kinds("run")
    assert [r[1] for r in runs] == ["wpctl set-volume @DEFAULT_AUDIO_SINK@ 10%-"], host.log
    assert host.kinds("submit") == [] and host.kinds("wake")


async def test_command_runs_within_1_s_of_the_end_of_speech(models_dir: Path, transcriber: stt.Transcriber) -> None:
    host = Host()
    p = pipeline(models_dir, transcriber, host)
    audio = wav("hey_jarvis_abaixa_volume")
    _, voice_end = voice_bounds(audio)
    t0 = time.monotonic()
    await play(p, audio, realtime=True)
    runs = host.kinds("run")
    assert runs, host.log
    # play() sleeps one block per block, so wall time tracks the recording
    delay = runs[0][2] - t0 - voice_end
    assert delay < 1.0, delay


async def test_portuguese_jarvis_found_by_the_transcription(models_dir: Path, transcriber: stt.Transcriber) -> None:
    host = Host()
    p = pipeline(models_dir, transcriber, host, transcript_wake=True)
    await play(p, wav("long_pt"))
    assert host.kinds("submit") == [("submit", "abre o editor de texto e escreve uma lista de compras.", "pt")]


REPLY = "Claro. Vou abrir o editor de texto agora e escrever a lista de compras para você."


class FakeEdge:
    def __init__(self, reply: np.ndarray) -> None:
        self.reply = reply

    async def synth(self, text: str, language: str, *, first_timeout: float = 1.5) -> tts.Clip:
        return tts.Clip((self.reply * 32767).astype(np.int16), RATE, "edge", 0.01)


async def barge_run(
    models_dir: Path,
    transcriber: stt.Transcriber,
    user_name: str | None,
    at: float = 1.5,
    *,
    aec: bool = True,
    raw_gate: bargein.Gate | None = None,
) -> dict[str, Any]:
    """Jarvis speaks; the user talks over him at ``at`` s. The room sends Jarvis's voice back to
    the raw mic at the user's level (plan 3413) only while he really plays; the echo-cancelled
    source keeps the user and an echo residue 26 dB down. That residue is an idealized filter
    (the real one is not loaded in this wave). ``aec=False``: no echo-cancelled source, as
    when the module is not loaded; ``user_name=None``: only Jarvis's own echo."""
    reply = wav("reply_pt")
    user = wav(user_name) if user_name else np.zeros(RATE, np.float32)
    host = Host()
    speaker = tts.Speaker(tts.Player(backend="null"), FakeEdge(reply), None)  # type: ignore[arg-type]
    gate = bargein.Gate(echo_rms=bargein.rms(reply[: int(at * RATE)] * 0.5 * 0.05))
    p = Pipeline(
        speech=detector(models_dir),
        transcribe=transcriber,
        host=host,
        barge=bargein.BargeDetector(detector(models_dir), gate),
        raw_gate=raw_gate,
        speaker=speaker,
        prefix=stt.load_prefix(),
    )
    p.request_started(1)
    speaker.say(REPLY, "pt", 1)
    while not speaker.speaking:  # noqa: ASYNC110 - the speaker exposes a flag, not an event
        await asyncio.sleep(0.005)
    n = len(reply) + 2 * RATE
    track = np.zeros(n, np.float32)
    s0 = int(at * RATE)
    track[s0 : s0 + len(user)] = user[: n - s0]
    onset = at + voice_bounds(user, 0.05)[0] if user_name else at
    rng = np.random.default_rng(0)
    pos = 0
    paused_wall = None
    for i in range(0, n - mic.BLOCK + 1, mic.BLOCK):
        playing = speaker.speaking and not speaker.paused
        echo = (
            reply[pos : pos + mic.BLOCK]
            if playing and pos + mic.BLOCK <= len(reply)
            else np.zeros(mic.BLOCK, np.float32)
        )
        if playing:
            pos += mic.BLOCK
        noise = rng.standard_normal(mic.BLOCK).astype(np.float32) * 0.002
        voice = track[i : i + mic.BLOCK]
        raw = voice * 0.5 + echo * 0.5 + noise
        p.feed(raw, voice * 0.45 + echo * 0.5 * 0.05 + noise if aec else None)
        if paused_wall is None and speaker.paused:
            paused_wall = time.perf_counter()
        await asyncio.sleep(0.001)
    await p.drain()
    await asyncio.sleep(0.05)
    out = {
        "log": host.log,
        "latency": p.timing.barge_trigger_sample / RATE - onset,
        "stop": speaker.player.last_stop_seconds,
        "busy": speaker.busy,
        "paused": speaker.paused,
    }
    await speaker.close()
    return out


async def test_talking_over_jarvis_pauses_within_0_5_s_and_para_tudo_cancels(
    models_dir: Path, transcriber: stt.Transcriber
) -> None:
    r = await barge_run(models_dir, transcriber, "user_para_tudo")
    assert r["log"][0] == ("post", "VoicePaused")
    assert 0 < r["latency"] <= 0.5, r["latency"]
    assert ("stop",) in r["log"] and any(e[0] == "heard" and e[2] == "barge:cancel" for e in r["log"])
    assert not r["busy"]


async def test_without_echo_cancelling_jarvis_never_pauses_himself(
    models_dir: Path, transcriber: stt.Transcriber
) -> None:
    r = await barge_run(models_dir, transcriber, None, aec=False)  # the default: module not loaded
    assert ("post", "VoicePaused") not in r["log"] and ("stop",) not in r["log"], r["log"]
    reply = wav("reply_pt")
    calibrated = bargein.Gate(echo_rms=bargein.rms(reply * 0.5))  # calibration's echo_raw_rms
    r = await barge_run(models_dir, transcriber, None, aec=False, raw_gate=calibrated)
    assert ("post", "VoicePaused") not in r["log"], r["log"]


async def test_a_short_unclear_voice_over_jarvis_cancels(models_dir: Path, transcriber: stt.Transcriber) -> None:
    r = await barge_run(models_dir, transcriber, "user_para")
    assert 0 < r["latency"] <= 0.5 and ("stop",) in r["log"]


async def test_an_understood_phrase_over_jarvis_becomes_the_next_request(
    models_dir: Path, transcriber: stt.Transcriber
) -> None:
    r = await barge_run(models_dir, transcriber, "user_abre_terminal")
    subs = [e for e in r["log"] if e[0] == "submit"]
    assert subs and phonetic.similarity(subs[0][1], "Abre o terminal, por favor.") > 85, r["log"]
    assert ("post", "VoiceResumed") in r["log"]


def test_local_voice_speaks_clear_portuguese(models_dir: Path, transcriber: stt.Transcriber) -> None:
    local = tts.LocalVoice(models_dir / models.PIPER_DIR)
    text = "Não consegui falar com o serviço de voz. Estou usando a voz local."
    clip = local.synth_sync(text)
    assert clip.source == "local" and clip.rate == 22050
    audio = clip.pcm.astype(np.float32) / 32768
    back = transcriber(
        np.interp(
            np.linspace(0, len(audio) - 1, int(len(audio) * RATE / clip.rate)), np.arange(len(audio)), audio
        ).astype(np.float32)
    )
    assert phonetic.similarity(back, text) > 85, back


@pytest.mark.skipif(
    os.environ.get("JARVIS_TEST_NETWORK") != "1", reason="real edge-tts only with JARVIS_TEST_NETWORK=1"
)
async def test_real_edge_tts_first_audio() -> None:
    edge = tts.EdgeVoice({"pt": "pt-BR-AntonioNeural", "en": tts.RYAN})
    clip = await edge.synth("Teste de voz.", "pt")
    assert clip.source == "edge" and clip.first_audio < 1.5 and len(clip.pcm) > 0
    print(f"edge first audio {clip.first_audio:.3f} s")


async def test_local_voice_takes_over_within_1_5_s_when_edge_is_blocked(
    models_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    local = tts.LocalVoice(models_dir / models.PIPER_DIR)
    import edge_tts

    async def blocked_stream(self: Any) -> Any:  # the service never answers (network blocked)
        await asyncio.sleep(3600)
        yield {}

    monkeypatch.setattr(edge_tts.Communicate, "stream", blocked_stream)
    blocked = tts.EdgeVoice({"pt": "pt-BR-AntonioNeural"})
    speaker = tts.Speaker(tts.Player(backend="null"), blocked, local)
    t0 = time.monotonic()
    speaker.say("A internet caiu, mas eu continuo falando.", "pt")
    while not speaker.player.first_frame_at:  # noqa: ASYNC110 - the player exposes a time, not an event
        await asyncio.sleep(0.005)
    took = speaker.player.first_frame_at - t0
    # edge-tts gets 1.4 s; Piper started 0.6 s earlier, so its first frame is out by 1.5 s
    assert speaker.stats.sources == ["local"] and tts.EDGE_DEADLINE <= took <= tts.FIRST_AUDIO_TIMEOUT, took
    print(f"local voice: first audio frame {took:.3f} s after the request")
    await speaker.close()
