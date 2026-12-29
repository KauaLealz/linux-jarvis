"""Pure parts of the voice: ring buffer, sources, endpoints, sound matching, commands."""

from __future__ import annotations

import datetime as dt
import stat
import sys
import threading
from pathlib import Path
from typing import Any, ClassVar

import numpy as np
import pytest

from linux_jarvis.audio import commands, mic, models, names, phonetic, quiet, stt, vad, wake
from linux_jarvis.audio.commands import Do

RATE = mic.RATE


# ------------------------------------------------------------------ mic


def test_ring_buffer_keeps_the_last_two_seconds() -> None:
    ring = mic.RingBuffer(2.0)
    data = np.arange(3 * RATE, dtype=np.float32)
    for block in mic.blocks(data):
        ring.extend(block)
    assert ring.total == len(data) - len(data) % mic.BLOCK
    last = ring.last(1.0)
    assert len(last) == RATE and last[-1] == ring.total - 1
    assert len(ring.since(0)) == 2 * RATE  # older audio is gone
    assert ring.since(ring.total - 10).tolist() == list(range(ring.total - 10, ring.total))


def test_choose_source_never_bluetooth_outside_a_call() -> None:
    srcs = [
        mic.Source("bluez_input.AA", bluetooth=True),
        mic.Source("alsa_output.monitor", monitor=True),
        mic.Source(mic.AEC_SOURCE),
        mic.Source("alsa_input.pci"),
        mic.Source("alsa_input.usb"),
    ]
    assert mic.choose_source(srcs, default="bluez_input.AA") == srcs[3]
    assert mic.choose_source(srcs, default="bluez_input.AA", in_call=True) == srcs[0]
    assert mic.choose_source(srcs, configured="alsa_input.usb") == srcs[4]
    assert mic.choose_source(srcs, configured="gone") is None
    assert mic.choose_source(srcs[:3]) is None


def test_source_from_pulse_reads_bus_and_monitor() -> None:
    class Info:
        name = "bluez_input.x"
        description = "Headset"
        proplist: ClassVar[dict[str, str]] = {"device.bus": "bluetooth"}
        monitor_of_sink = 0xFFFFFFFF

    s = mic.source_from_pulse(Info())
    assert s.bluetooth and not s.monitor


def test_capture_command_is_parec_16k_mono_and_falls_back_to_pw_record() -> None:
    cmd = mic.capture_command("alsa_input.pci", parec="/usr/bin/parec")
    assert cmd[0] == "/usr/bin/parec" and "--rate=16000" in cmd and "--channels=1" in cmd
    assert "--format=s16le" in cmd and "--device=alsa_input.pci" in cmd and "--raw" in cmd
    pw = mic.capture_command("src", parec="", pw_record="/usr/bin/pw-record")
    assert pw[0] == "/usr/bin/pw-record" and "--target=src" in pw
    with pytest.raises(FileNotFoundError):
        mic.capture_command("src", parec="", pw_record="")


def test_aec_module_args() -> None:
    args = mic.aec_module_args("alsa_input.pci", "alsa_output.pci")
    assert f"source_name={mic.AEC_SOURCE}" in args and f"sink_name={mic.AEC_SINK}" in args
    assert "source_master=alsa_input.pci" in args and "aec_method=webrtc" in args


async def test_load_aec_calls_module_load() -> None:
    calls: list[tuple[str, str]] = []

    class Pulse:
        async def module_load(self, name: str, args: str) -> int:
            calls.append((name, args))
            return 42

        async def module_unload(self, idx: int) -> None:
            calls.append(("unload", str(idx)))

    assert await mic.load_aec(Pulse(), "m", "s") == 42
    await mic.unload_aec(Pulse(), 42)
    assert calls[0][0] == "module-echo-cancel" and calls[1] == ("unload", "42")


def test_parec_stream_reads_blocks_and_closing_ends_the_process(tmp_path: Path) -> None:
    fake = tmp_path / "parec"
    fake.write_text(
        f"#!{sys.executable}\nimport sys,time\n"
        "sys.stdout.buffer.write(bytes(1024*5)); sys.stdout.buffer.flush()\n"
        "time.sleep(30)\n"
    )
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    got: list[np.ndarray] = []
    stream = mic.ParecStream([str(fake)], got.append)
    stream.start()
    for _ in range(200):
        if len(got) >= 5:
            break
        import time

        time.sleep(0.01)
    assert len(got) == 5 and got[0].dtype == np.float32 and len(got[0]) == mic.BLOCK
    proc = stream.proc
    stream.close()
    assert proc is not None and proc.poll() is not None  # the mic process is gone (indicator off)


def test_models_verify_and_link(tmp_path: Path) -> None:
    f = tmp_path / "m" / "a.onnx"
    f.parent.mkdir()
    f.write_bytes(b"hello")
    good = models.ModelFile("a.onnx", models.sha256(f), "x")
    bad = models.ModelFile("b.onnx", "0" * 64, "x")
    checks = models.verify(tmp_path / "m", files=(good, bad))
    assert [c.ok for c in checks] == [True, False] and checks[1].problem == "missing"
    f.write_bytes(b"changed!")
    assert models.verify(tmp_path / "m", files=(good,))[0].problem == "wrong sha256"
    cache = tmp_path / "cache"
    (cache / "models").mkdir(parents=True)
    (cache / "models" / "silero_vad.onnx").write_bytes(b"x")
    assert models.link_from(cache, tmp_path / "dest") == ["silero_vad.onnx"]
    assert (tmp_path / "dest" / "silero_vad.onnx").is_symlink()


def test_prefix_asset_is_shipped() -> None:
    audio = mic.read_wav(models.PREFIX_WAV)
    assert 0.5 < len(audio) / RATE < 2.0


# ------------------------------------------------------------------ endpoints


def run_flags(flags: list[bool], ep: vad.Endpointer | None = None) -> list[tuple[str, float]]:
    ep = ep or vad.Endpointer()
    out = []
    now = 0
    for f in flags:
        now += mic.BLOCK
        out += [(m.kind.value, round(m.sample / RATE, 3)) for m in ep.update(f, now)]
    return out


def blocks_of(seconds: float) -> int:
    return round(seconds * RATE / mic.BLOCK)


def test_short_command_ends_after_0_4_s_of_silence() -> None:
    flags = [False] * 10 + [True] * blocks_of(0.6) + [False] * blocks_of(1.0)
    marks = run_flags(flags)
    kinds = [k for k, _ in marks]
    assert kinds == ["start", "early", "end"]
    early_at = next(t for k, t in marks if k == "early")
    flip = (10 + blocks_of(0.6) + 1) * mic.BLOCK / RATE
    assert early_at == pytest.approx(flip, abs=0.04)
    # END comes 0.4 s after the voice stopped (Silero's flip is 0.15 s after it)
    ep = vad.Endpointer()
    now = 0
    end_at = None
    for f in flags:
        now += mic.BLOCK
        for m in ep.update(f, now):
            if m.kind is vad.Kind.END:
                end_at = now
    voice_end = flip - vad.EARLY_SILENCE
    assert end_at is not None and end_at / RATE - voice_end == pytest.approx(0.4, abs=0.04)


def test_long_sentence_waits_0_8_s_and_resumes() -> None:
    flags = [True] * blocks_of(2.5) + [False] * blocks_of(0.5) + [True] * blocks_of(1.0) + [False] * blocks_of(1.5)
    marks = [k for k, _ in run_flags([False] * 5 + flags)]
    assert marks == ["start", "early", "resume", "early", "end"]
    ep = vad.Endpointer()
    ep.start, ep.silence_from = 0, int((2.5 + vad.PRE_ROLL) * RATE)
    assert ep.pause_needed() == int(vad.LONG_PAUSE * RATE)
    ep.silence_from = int((1.0 + vad.PRE_ROLL) * RATE)
    assert ep.pause_needed() == int(vad.SHORT_PAUSE * RATE)


def test_max_speech_cuts_at_20_s() -> None:
    marks = run_flags([True] * blocks_of(21))
    assert [k for k, _ in marks] == ["start", "end"]


# ------------------------------------------------------------------ sound matching


@pytest.mark.parametrize(
    ("a", "b"),
    [("Abaixe o volume.", "abaixa o volume"), ("Djárvis", "jarvis"), ("próxima música", "proxima musica")],
)
def test_phonetic_keys_match_spelling_variants(a: str, b: str) -> None:
    assert phonetic.similarity(a, b) >= 90


def test_is_latin_spots_cyrillic() -> None:
    assert not phonetic.is_latin("Пауза") and phonetic.is_latin("Pausa, ação")


@pytest.mark.parametrize(
    ("text", "do"),
    [
        ("Hey Jarvis! Abaixe o volume.", Do.VOLUME_DOWN),
        ("Jarvis, para tudo.", Do.STOP),
        ("Pode parar", Do.STOP),
        ("Cancela", Do.STOP),
        ("Continua.", Do.RESUME),
        ("Aumenta o volume", Do.VOLUME_UP),
        ("Pausa a música.", Do.MEDIA_PAUSE),
        ("Próxima música", Do.MEDIA_NEXT),
        ("Trava a tela.", Do.LOCK),
        ("Fica mudo", Do.MUTE),
        ("Para de ouvir", Do.LISTEN_OFF),
        ("Para de olhar", Do.WATCH_OFF),
        ("Modo cauteloso", Do.MODE_CAREFUL),
        ("Que horas são?", Do.TIME),
        ("Que dia é hoje?", Do.DATE),
        ("Hey Jarvis, turn the volume down", Do.VOLUME_DOWN),
        ("What time is it?", Do.TIME),
        ("Lock the screen.", Do.LOCK),
        ("Next song", Do.MEDIA_NEXT),
    ],
)
def test_direct_commands_match(text: str, do: Do) -> None:
    m = commands.match(text)
    assert m is not None and m.do is do


@pytest.mark.parametrize(("text", "value"), [("volume em 30", 30), ("Volume em trinta.", 30), ("volume to 75%", 75)])
def test_volume_level(text: str, value: int) -> None:
    m = commands.match(text)
    assert m is not None and m.do is Do.VOLUME_SET and m.value == value


@pytest.mark.parametrize(
    "text",
    [
        "Abre o editor de texto e escreve uma lista de compras.",
        "Manda o relatório de hoje para a Ana.",
        "Para que serve esse botão?",
        "O volume do livro está na estante.",
        "Continua chovendo lá fora.",
        "Que horas a reunião começa amanhã?",
        "Can you open the terminal for me?",
        "Stop by the store on your way home.",
        "Pausa para o café às três.",
        "Trava de segurança da porta.",
        "Next week we travel.",
        "Ele ficou mudo na reunião.",
        "Lê o e-mail da Ana.",
        "Qual o tempo amanhã?",
        "Para",
        "Stop",
    ],
)
def test_common_sentences_are_not_commands(text: str) -> None:
    assert commands.match(text) is None


def test_single_words_count_only_over_jarvis() -> None:
    assert commands.match("Para.") is None
    m = commands.match("Para.", single=True)
    assert m is not None and m.do is Do.STOP
    m = commands.match("stop", single=True)
    assert m is not None and m.do is Do.STOP


def test_run_lines_use_wpctl_playerctl_loginctl() -> None:
    def lines(text: str, **kw: Any) -> list[str]:
        m = commands.match(text)
        assert m is not None
        return commands.run_commands(m, **kw)

    assert lines("abaixa o volume") == ["wpctl set-volume @DEFAULT_AUDIO_SINK@ 10%-"]
    assert lines("aumenta o volume") == ["wpctl set-volume -l 1.0 @DEFAULT_AUDIO_SINK@ 10%+"]
    assert lines("volume em 30") == ["wpctl set-volume @DEFAULT_AUDIO_SINK@ 0.30"]
    assert lines("pausa a música", playerctl=True) == ["playerctl --all-players pause"]
    assert lines("próxima música", playerctl=True) == ["playerctl --all-players next"]
    players = ["org.mpris.MediaPlayer2.spotify", "org.mpris.MediaPlayer2.firefox.instance_1_9", "evil; rm -rf ~"]
    assert lines("pausa a música", playerctl=False, players=players) == [
        "busctl --user call org.mpris.MediaPlayer2.spotify /org/mpris/MediaPlayer2 org.mpris.MediaPlayer2.Player Pause",
        "busctl --user call org.mpris.MediaPlayer2.firefox.instance_1_9 /org/mpris/MediaPlayer2 "
        "org.mpris.MediaPlayer2.Player Pause",
    ]
    assert lines("pausa a música", playerctl=False) == []
    assert lines("trava a tela") == ["loginctl lock-session"]
    assert lines("que horas são") == []


def test_offer_answers_only_while_an_offer_is_open() -> None:
    assert commands.match("pode") is None and commands.match("agora não") is None
    for text, do in [
        ("pode", Do.OFFER_YES),
        ("quero", Do.OFFER_YES),
        ("sim", Do.OFFER_YES),
        ("agora não", Do.OFFER_NOT_NOW),
        ("não sugere isso", Do.OFFER_NEVER),
        ("Jarvis, pode.", Do.OFFER_YES),
    ]:
        m = commands.match(text, offer=True)
        assert m is not None and m.do is do, text


def test_question_answers_only_while_a_question_is_open() -> None:
    assert commands.match("sim") is None and commands.match("não") is None
    for text, do in [
        ("sim", Do.ANSWER_YES),
        ("pode", Do.ANSWER_YES),
        ("Jarvis, pode sim.", Do.ANSWER_YES),
        ("yes", Do.ANSWER_YES),
        ("não", Do.ANSWER_NO),
        ("Não.", Do.ANSWER_NO),
        ("agora não", Do.ANSWER_NO),  # the question wins over an open offer
        ("no", Do.ANSWER_NO),
    ]:
        m = commands.match(text, offer=True, question=True)
        assert m is not None and m.do is do, text
    m = commands.match("cancela", question=True)
    assert m is not None and m.do is Do.STOP  # "cancela" still stops the whole task
    m = commands.match("abre o terminal", question=True)
    assert m is None


def test_watch_interval_by_voice() -> None:
    m = commands.match("olha a cada 5 minutos")
    assert m is not None and m.do is Do.WATCH_EVERY and m.value == 300
    m = commands.match("Olha a cada dez minutos.")
    assert m is not None and m.value == 600
    m = commands.match("look every 30 seconds")
    assert m is not None and m.value == 30
    m = commands.match("para de olhar")
    assert m is not None and m.do is Do.WATCH_OFF


def test_time_and_date_answers() -> None:
    now = dt.datetime(2026, 12, 28, 15, 40)
    assert commands.say_time(now, "pt") == "São 15h40."
    assert commands.say_time(now, "en") == "It's 3:40 PM."
    assert commands.say_time(now.replace(minute=0), "pt") == "São 15 horas."
    assert commands.say_date(now, "pt") == "Hoje é segunda-feira, 28 de dezembro."
    assert commands.say_date(now, "en") == "Today is Monday, December 28."


def test_screen_locked_allows_only_sound_commands() -> None:
    assert Do.VOLUME_DOWN in commands.SOUND and Do.STOP in commands.SOUND
    assert Do.LOCK not in commands.SOUND and Do.TIME not in commands.SOUND


# ------------------------------------------------------------------ names, wake, language


def test_name_correction_uses_memory_names() -> None:
    fix = names.NameCorrector(["Plane", "Outline", "Ana Souza", "VS Code"])
    assert fix.correct("abre o plano") == "abre o Plane"
    assert fix.correct("cria um documento no outlaine") == "cria um documento no Outline"
    assert fix.correct("manda para a Ana Sousa") == "manda para a Ana Souza"
    assert fix.correct("abre o editor de texto") == "abre o editor de texto"
    assert names.NameCorrector().correct("plano") == "plano"


def test_wake_verdicts_and_name_in_text() -> None:
    assert wake.verdict(0.97) is wake.Verdict.ANSWER
    assert wake.verdict(0.6) is wake.Verdict.CONFIRM
    assert wake.verdict(0.3) is wake.Verdict.NO
    assert wake.verdict(0.6, confirm=0.7) is wake.Verdict.NO
    assert wake.has_name("Hey Jarvis! Abaixe o volume.")
    assert wake.has_name("Djárvis, que horas são?")
    assert not wake.has_name("Já vi o filme ontem.")
    assert not wake.has_name("Abre o jardim de inverno")
    assert wake.strip_name("Hey Jarvis! Abaixe o volume.") == "Abaixe o volume."
    assert wake.strip_name("Abre o editor") == "Abre o editor"


def test_template_detector_scores_its_own_word_higher_than_noise() -> None:
    rng = np.random.default_rng(0)
    t = np.arange(int(0.7 * RATE)) / RATE

    def word(f0: float, jitter: float) -> np.ndarray:
        sweep = np.sin(2 * np.pi * (f0 + 600 * t + jitter) * t) * np.hanning(len(t))
        return (sweep * 0.5 + rng.standard_normal(len(t)) * 0.01).astype(np.float32)

    det = wake.TemplateDetector([wake.features(word(300, j)) for j in (0, 5, -5, 10)])
    det.fit()
    same = det.score(word(300, 3))
    other = det.score((rng.standard_normal(len(t)) * 0.3).astype(np.float32))
    assert same > 0.8 and other < same / 2


def test_language_of() -> None:
    assert stt.language_of("Abre o editor de texto") == "pt"
    assert stt.language_of("Open the text editor please") == "en"
    assert stt.language_of("Que horas são?") == "pt"
    assert stt.language_of("ok", default="en") == "en"


def test_strip_prefix() -> None:
    assert stt.strip_prefix("Teste de voz. Pausa.") == "Pausa."
    assert stt.strip_prefix("Teste de vós, para tudo") == "para tudo"
    assert stt.strip_prefix("Pausa.") == "Pausa."


def test_speculator_reuses_the_early_result() -> None:
    calls: list[int] = []

    def transcribe(audio: np.ndarray) -> str:
        calls.append(len(audio))
        return f"len {len(audio)}"

    spec = stt.Speculator(transcribe)
    spec.start(0, 100, np.zeros(100, np.float32))
    assert spec.result(0, 90, np.zeros(90, np.float32)) == "len 100"
    spec.start(0, 100, np.zeros(100, np.float32))
    spec.drop()  # the person kept talking
    assert spec.result(0, 300, np.zeros(300, np.float32)) == "len 300"
    assert calls[0] == 100 and 300 in calls  # the dropped early decode is never used
    spec.close()


def test_speculator_cancels_stale_decodes_that_have_not_started() -> None:
    gate = threading.Event()
    calls: list[int] = []

    def transcribe(audio: np.ndarray) -> str:
        calls.append(len(audio))
        gate.wait(2)
        return f"len {len(audio)}"

    spec = stt.Speculator(transcribe)
    spec.start(0, 100, np.zeros(100, np.float32))  # runs (blocked on the gate)
    spec.start(0, 200, np.zeros(200, np.float32))  # queued behind it
    queued = spec._job
    spec.start(0, 300, np.zeros(300, np.float32))  # the person paused again: 200 is stale
    assert queued is not None and queued.future.cancelled()
    gate.set()
    assert spec.result(0, 300, np.zeros(300, np.float32)) == "len 300"
    assert 200 not in calls  # the stale guess never ran
    spec.close()


# ------------------------------------------------------------------ quiet hours


@pytest.mark.parametrize(
    ("spec", "hour", "minute", "quiet_now"),
    [
        ("22:00-07:30", 23, 0, True),
        ("22:00-07:30", 7, 0, True),
        ("22:00-07:30", 7, 30, False),
        ("22:00-07:30", 12, 0, False),
        ("13:00-14:00", 13, 30, True),
        ("", 23, 0, False),
    ],
)
def test_quiet_hours(spec: str, hour: int, minute: int, quiet_now: bool) -> None:
    assert quiet.is_quiet(spec, dt.datetime(2026, 12, 28, hour, minute)) is quiet_now


# ------------------------------------------------------------------ permissions by voice (P5)


@pytest.mark.parametrize(
    ("text", "do", "seconds"),
    [
        ("Jarvis, modo autônomo", Do.MODE_AUTO, None),
        ("modo autônomo por uma hora", Do.MODE_AUTO, 3600),
        ("Jarvis, modo automático por 30 minutos", Do.MODE_AUTO, 1800),
        ("modo equilibrado por duas horas e meia", Do.MODE_BALANCED, 9000),
        ("modo autônomo por meia hora", Do.MODE_AUTO, 1800),
        ("autonomous mode for an hour", Do.MODE_AUTO, 3600),
        ("careful mode for ten minutes", Do.MODE_CAREFUL, 600),
    ],
)
def test_modes_by_voice_with_and_without_a_deadline(text: str, do: Do, seconds: int | None) -> None:
    m = commands.match(text)
    assert m is not None and m.do is do and m.value == seconds


@pytest.mark.parametrize(
    ("text", "do", "name"),
    [
        ("Jarvis, bloqueia o WhatsApp", Do.APP_BLOCK, "whatsapp"),
        ("libera o Slack", Do.APP_ALLOW, "slack"),
        ("o Discord só quando eu pedir", Do.APP_ON_REQUEST, "discord"),
        ("só quando eu pedir pro Telegram", Do.APP_ON_REQUEST, "telegram"),
        ("Jarvis, nunca olhe este site", Do.APP_BLOCK, commands.HERE_SITE),
        ("never look at this site", Do.APP_BLOCK, commands.HERE_SITE),
        ("bloqueia este app", Do.APP_BLOCK, commands.HERE_APP),
        ("block Google Chrome", Do.APP_BLOCK, "google chrome"),
    ],
)
def test_app_and_site_permissions_by_voice(text: str, do: Do, name: str) -> None:
    m = commands.match(text)
    assert m is not None and m.do is do and m.name == name


def test_permission_phrases_leave_sentences_and_the_screen_alone() -> None:
    m = commands.match("bloqueia a tela")
    assert m is not None and m.do is Do.LOCK
    assert commands.match("bloqueia o número da Ana no WhatsApp") is None  # a sentence for Claude
    assert commands.match("modo autônomo por enquanto") is None  # no clear deadline: not a forever mode


def test_resolve_app_against_apps_toml_keys() -> None:
    apps = ["com.rtosta.zapzap", "org.telegram.desktop", "google-chrome", "org.gnome.Nautilus", "whatsapp"]
    sites = ["web.whatsapp.com", "meubanco.com.br"]
    assert commands.resolve_app("whatsapp", apps, sites) == [("whatsapp", False), ("web.whatsapp.com", True)]
    assert commands.resolve_app("whats app", apps, sites) == [("whatsapp", False), ("web.whatsapp.com", True)]
    assert commands.resolve_app("telegram", apps, sites) == [("org.telegram.desktop", False)]
    assert commands.resolve_app("google chrome", apps, sites) == [("google-chrome", False)]
    assert commands.resolve_app("meu banco", apps, sites) == [("meubanco.com.br", True)]
    assert commands.resolve_app("gnome", apps, sites) == []  # a generic part names no app
    assert commands.resolve_app("espaco no disco", apps, sites) == []


def test_parec_stream_reports_an_end_it_did_not_ask_for(tmp_path: Path) -> None:
    fake = tmp_path / "parec"
    fake.write_text(f"#!{sys.executable}\nimport time\ntime.sleep(30)\n")
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    ended: list[str] = []
    stream = mic.ParecStream([str(fake)], lambda b: None, on_end=lambda: ended.append("gone"))
    stream.start()
    stream.close()  # our own close: not a lost microphone
    assert stream.ended.wait(2) and ended == []
    quick = tmp_path / "quick"
    quick.write_text(f"#!{sys.executable}\n")
    quick.chmod(quick.stat().st_mode | stat.S_IEXEC)
    stream = mic.ParecStream([str(quick)], lambda b: None, on_end=lambda: ended.append("gone"))
    stream.start()  # the source went away: parec exits by itself
    assert stream.ended.wait(2) and ended == ["gone"]
    stream.close()
