"""Measurements for the evidence file: RAM with the voice loaded, edge-tts first audio.

    uv run python tests/audio/prove_voice.py [--network]

No microphone, no speakers (miniaudio NULL backend). With --network, sentences go to
edge-tts (text only).
"""

from __future__ import annotations

import asyncio
import resource
import sys
import time
from pathlib import Path

import numpy as np

from linux_jarvis.audio import mic, models, stt, tts, vad, wake
from tests.audio.make_fixtures import CACHE, fixtures_dir


def rss_mb() -> int:
    for line in Path("/proc/self/status").read_text().splitlines():
        if line.startswith("VmRSS:"):
            return int(line.split()[1]) // 1024
    return 0


async def edge_times() -> None:
    voice = tts.EdgeVoice({"pt": "pt-BR-AntonioNeural", "en": tts.RYAN})
    text_pt = (
        "Claro. Abri o editor de texto e escrevi a lista de compras. Quer que eu salve na sua pasta de documentos?"
    )
    text_en = "Sure. I opened the text editor and wrote the shopping list."
    for lang, text in (("pt", text_pt), ("en", text_en)):
        for s in tts.sentences(text, lang):
            t0 = time.monotonic()
            try:
                clip = await voice.synth(s, lang)
                total = time.monotonic() - t0
                print(
                    f"edge {lang} {voice.voice(lang)}: first audio {clip.first_audio * 1000:.0f} ms, "
                    f"total {total * 1000:.0f} ms, {len(clip.pcm) / clip.rate:.2f} s of audio: {s!r}"
                )
            except Exception as exc:
                print(f"edge {lang}: FAILED {type(exc).__name__}: {s!r}")


def main() -> None:
    d = Path("/tmp/voice-proof-models")
    d.mkdir(exist_ok=True)
    models.link_from(CACHE, d)
    print(f"rss start {rss_mb()} MB")
    t0 = time.monotonic()
    tr = stt.Transcriber(d / models.PARAKEET_DIR)
    print(f"parakeet loaded in {time.monotonic() - t0:.2f} s, rss {rss_mb()} MB")
    vad.SpeechDetector(d / "silero_vad.onnx")
    vad.SpeechDetector(d / "silero_vad.onnx")
    w = wake.WakeModels([d / models.WAKE_DIR / "hey_jarvis.onnx"])
    print(f"+ 2 VAD + wake word, rss {rss_mb()} MB")
    local = tts.LocalVoice(d / models.PIPER_DIR)
    print(f"+ local Piper voice, rss {rss_mb()} MB")
    audio = mic.read_wav(fixtures_dir() / "long_pt.wav")
    for b in mic.blocks(audio):
        w.score(b)
    t1 = time.monotonic()
    text = tr(np.concatenate([audio] * 4))  # 20 s segment: Parakeet's peak
    print(f"decode 20 s in {time.monotonic() - t1:.2f} s ({text[:40]}...)")
    t2 = time.monotonic()
    clip = local.synth_sync("Não consegui falar com o serviço de voz. Estou usando a voz local.")
    print(f"piper 1 sentence in {time.monotonic() - t2:.2f} s for {len(clip.pcm) / clip.rate:.2f} s of audio")
    print(f"rss now {rss_mb()} MB, peak {resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024} MB")
    if "--network" in sys.argv:
        asyncio.run(edge_times())


if __name__ == "__main__":
    main()
