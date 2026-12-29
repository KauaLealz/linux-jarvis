"""Generate the voice test recordings (fixture audio only; never a microphone).

    uv run python tests/audio/make_fixtures.py            # writes to fixtures_dir()

Speech comes from edge-tts (only the text goes to Microsoft, as the plan intends) and
from the local Piper voice in sherpa-onnx. Mixes (echo, noise) are made here with numpy.
Everything is 16 kHz mono int16 WAV. The files are not committed: they are rebuilt
from this script, which keeps the repository small.
"""

from __future__ import annotations

import asyncio
import os
import sys
import wave
from pathlib import Path

import numpy as np

RATE = 16000
CACHE = Path(os.environ.get("JARVIS_RESEARCH_CACHE", Path.home() / ".cache" / "jarvis-research-da"))


def fixtures_dir() -> Path:
    return Path(os.environ.get("JARVIS_AUDIO_FIXTURES", Path.home() / ".cache" / "linux-jarvis" / "test-audio"))


def write_wav(path: Path, audio: np.ndarray, rate: int = RATE) -> None:
    pcm = np.clip(audio, -1.0, 1.0)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes((pcm * 32767).astype("<i2").tobytes())


def read_wav(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as w:
        assert w.getframerate() == RATE and w.getnchannels() == 1
        return np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(np.float32) / 32768


def resample(audio: np.ndarray, src: int, dst: int = RATE) -> np.ndarray:
    if src == dst:
        return audio.astype(np.float32)
    n = round(len(audio) * dst / src)
    return np.interp(np.linspace(0, len(audio) - 1, n), np.arange(len(audio)), audio).astype(np.float32)


async def edge(text: str, voice: str) -> np.ndarray:
    import edge_tts
    import miniaudio

    mp3 = b""
    async for chunk in edge_tts.Communicate(text, voice).stream():
        if chunk["type"] == "audio":
            mp3 += chunk.get("data", b"")
    pcm = miniaudio.decode(mp3, output_format=miniaudio.SampleFormat.SIGNED16, nchannels=1, sample_rate=RATE)
    return np.asarray(pcm.samples, np.float32) / 32768


def piper(text: str, voice: str = "cadu") -> np.ndarray:
    import sherpa_onnx

    d = CACHE / "tts" / f"vits-piper-pt_BR-{voice}-medium-int8"
    tts = sherpa_onnx.OfflineTts(
        sherpa_onnx.OfflineTtsConfig(
            model=sherpa_onnx.OfflineTtsModelConfig(
                vits=sherpa_onnx.OfflineTtsVitsModelConfig(
                    model=str(d / f"pt_BR-{voice}-medium.onnx"),
                    tokens=str(d / "tokens.txt"),
                    data_dir=str(d / "espeak-ng-data"),
                ),
                num_threads=2,
            ),
            max_num_sentences=1,
        )
    )
    out = tts.generate(text, sid=0, speed=1.0)
    return resample(np.asarray(out.samples, np.float32), out.sample_rate)


def silence(seconds: float) -> np.ndarray:
    return np.zeros(int(seconds * RATE), np.float32)


def pad(audio: np.ndarray, before: float = 0.5, after: float = 1.2) -> np.ndarray:
    return np.concatenate([silence(before), audio, silence(after)])


def noise(seconds: float, level: float = 0.01, seed: int = 1) -> np.ndarray:
    return (np.random.default_rng(seed).standard_normal(int(seconds * RATE)) * level).astype(np.float32)


def mix(base: np.ndarray, other: np.ndarray, at: float, gain: float = 1.0) -> np.ndarray:
    out = base.copy()
    start = int(at * RATE)
    end = min(len(out), start + len(other))
    out[start:end] += other[: end - start] * gain
    return out


ANTONIO = "pt-BR-AntonioNeural"
RYAN = "en-GB-RyanNeural"
GUY = "en-US-GuyNeural"


async def build(out: Path) -> None:
    clips: dict[str, np.ndarray] = {}
    for name, text, voice in [
        ("hey_jarvis_ryan", "Hey Jarvis.", RYAN),
        ("hey_jarvis_guy", "Hey Jarvis.", GUY),
        ("abaixa_volume", "Abaixa o volume.", ANTONIO),
        ("para_tudo", "Para tudo.", ANTONIO),
        ("pausa", "Pausa.", ANTONIO),
        ("continua", "Continua.", ANTONIO),
        ("long_pt", "Jarvis, abre o editor de texto e escreve uma lista de compras.", ANTONIO),
        ("que_horas", "Que horas são?", ANTONIO),
        ("reply_pt", "Claro. Vou abrir o editor de texto agora e escrever a lista de compras para você.", ANTONIO),
        ("prefix_pt", "Teste de voz.", ANTONIO),
    ]:
        clips[name] = await edge(text, voice)
    clips["user_para"] = piper("Para.", "cadu")
    clips["user_para_tudo"] = piper("Para tudo.", "cadu")
    clips["user_abre_terminal"] = piper("Abre o terminal, por favor.", "cadu")
    clips["prefix_piper"] = piper("Teste de voz.", "faber")

    for name in ("hey_jarvis_ryan", "hey_jarvis_guy", "abaixa_volume", "pausa", "long_pt", "que_horas", "para_tudo"):
        write_wav(out / f"{name}.wav", pad(clips[name]))
    write_wav(out / "prefix_pt.wav", clips["prefix_pt"])
    write_wav(out / "prefix_piper.wav", clips["prefix_piper"])

    # "Hey Jarvis" then the request in the same breath (two voices, joined by 0.25 s).
    wake_then = np.concatenate([clips["hey_jarvis_guy"], silence(0.25), clips["abaixa_volume"]])
    write_wav(out / "hey_jarvis_abaixa_volume.wav", pad(wake_then) + noise(len(pad(wake_then)) / RATE, 0.001))

    # Barge-in mixes. The raw mic hears Jarvis's own voice back at the same level as the
    # user (plan 3413) and the user starting at 1.5 s. The echo-cancelled source keeps the
    # user and leaves a residue of the echo 26 dB down (what a working AEC leaves).
    reply = pad(clips["reply_pt"], 0.2, 0.5)
    for user_name in ("user_para", "user_abre_terminal"):
        user = clips[user_name]
        raw = mix(reply * 0.5, user, 1.5, 0.5) + noise(len(reply) / RATE, 0.002, 2)
        aec = mix(reply * 0.5 * 0.05, user, 1.5, 0.45) + noise(len(reply) / RATE, 0.002, 3)
        write_wav(out / f"barge_{user_name}_raw.wav", raw)
        write_wav(out / f"barge_{user_name}_aec.wav", aec)
    write_wav(out / "reply_pt.wav", reply)
    for user_name in ("user_para", "user_para_tudo", "user_abre_terminal"):
        write_wav(out / f"{user_name}.wav", clips[user_name])
    # Noise only (a door, a cough-like burst) over Jarvis speaking: must not cancel.
    burst = (np.random.default_rng(4).standard_normal(int(0.12 * RATE)) * 0.3).astype(np.float32)
    write_wav(out / "barge_noise_aec.wav", mix(reply * 0.5 * 0.05, burst, 1.5) + noise(len(reply) / RATE, 0.002, 5))
    write_wav(out / "noise_only.wav", noise(3.0, 0.01, 6))
    print(f"fixtures written to {out}")


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else fixtures_dir()
    target.mkdir(parents=True, exist_ok=True)
    asyncio.run(build(target))
