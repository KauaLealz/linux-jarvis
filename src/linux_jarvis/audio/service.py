"""The voice subsystem: wires mic, wake word, STT, direct commands and speech into jarvisd.

Plan 574-634 (V1-V9) and 2085-2219. Registers the ``talk`` socket command and listens
to ``Say``, ``StopRequested``, ``MuteRequested``, ``TalkRequested``, ``RequestStarted`` /
``RequestDone``, ``ScreenLocked``, ``CallStarted`` / ``CallEnded`` and
``MicrophoneChanged``. The audio work runs on ``ctx.audio_loop``; Claude, tools and
notifications run on the core loop.

Environment for runs on recordings (never needed in normal use):
    JARVIS_MIC_FILE   a 16 kHz mono WAV played in real time instead of the microphone
    JARVIS_AEC_FILE   the same for the echo-cancelled source
    JARVIS_AUDIO_OUT  "null" plays into miniaudio's NULL backend (no sound)
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import shutil
import threading
import time
import tomllib
from collections.abc import Coroutine
from pathlib import Path
from typing import Any

import numpy as np

from linux_jarvis import brand, errors, i18n
from linux_jarvis.audio import ask, calibrate, commands, ducking, hotkeys, mic, models, quiet, stt, tts, vad, wake
from linux_jarvis.audio.api import Transcriber
from linux_jarvis.audio.bargein import BargeDetector, Gate
from linux_jarvis.audio.events import AppPermissionRequested, Heard, ModeRequested, WakeHeard
from linux_jarvis.audio.names import NameCorrector
from linux_jarvis.audio.pipeline import Pipeline, Thresholds
from linux_jarvis.core.events import (
    ActiveWindowChanged,
    CallEnded,
    CallStarted,
    Event,
    MicrophoneChanged,
    MuteRequested,
    OfferMade,
    OfferReplied,
    RequestDone,
    RequestStarted,
    Say,
    ScreenLocked,
    StopRequested,
    TalkRequested,
)
from linux_jarvis.policy.types import (
    Answer,
    AppPermission,
    AskChannel,
    Mode,
    Origin,
    PolicyControls,
    Question,
    RequestContext,
)
from linux_jarvis.schedule.lock import ScreenLockWatch
from linux_jarvis.subsystem import DaemonContext, DoctorCheck, Level, StatusValue, Subsystem, SubsystemStatus

log = logging.getLogger(__name__)

NAMES_REFRESH = 600.0
DUCKED_FILE = "ducked.json"  # volumes saved while other apps are ducked (state dir)
MIC_SETTLE = 0.5  # a plug or unplug sends several sound-server events at once
#: Waits before reopening a capture that ended on its own, longer each time it fails again.
MIC_RETRY = (1.0, 2.0, 5.0, 10.0, 30.0, 60.0)
MIC_STABLE = 30.0  # a capture that ran this long starts the waits over
RUN_TIMEOUT = 5
# shortcut: with voice.keep_model_loaded = false, Parakeet is freed after 5 idle minutes
# (the plan gives no number); loading it again takes 1.6-22 s. Tune with real use.
RELEASE_IDLE = 300.0
RELEASE_CHECK = 30.0

i18n.register(
    "voice",
    {
        "en": {
            "voice.mic.waiting": "open, waiting for “{name}”",
            "voice.mic.listening": "listening to you",
            "voice.mic.speaking": "speaking",
            "voice.mic.working": "open, working",
            "voice.mic.muted": "muted (jarvis mute off opens it)",
            "voice.mic.loading": "loading the voice models",
            "voice.mic.missing": "no microphone found",
            "voice.mic.failed": "voice is off: {detail}",
            "voice.mic.quiet": "{state}; quiet hours, answers in writing",
            "voice.talk.muted.what": "The microphone is muted.",
            "voice.talk.muted.fix": "Open it with: {slug} mute off",
            "voice.talk.off.what": "The voice is not ready: {detail}",
            "voice.talk.off.fix": "Run {slug} doctor to see what is missing.",
            "voice.models.what": "The voice models are missing or damaged: {files}.",
            "voice.models.fix": "Reinstall them with: {slug} update (or run the installer again).",
            "voice.parec.what": "parec is not installed, so the microphone cannot be read.",
            "voice.parec.fix": "Install it with: sudo apt install pulseaudio-utils",
            "voice.nomic.what": "No microphone was found (a Bluetooth headset's mic is used only in calls).",
            "voice.nomic.fix": "Plug in a microphone or pick one in Settings > Sound, then run {slug} doctor.",
            "voice.brain.failed": "I could not reach Claude: {what}",
            "voice.brain.crashed": "Something went wrong with that request; {slug} doctor shows more.",
            "voice.run.failed": "That did not work: {reason}",
            "voice.doctor.voice": "Microphone, transcription and voice",
            "voice.doctor.aec": "Echo cancelling for talking over {name}",
            "voice.doctor.aec.detail": (
                "Without it, talking over {name} pauses him only with a headset, after the voice calibration."
            ),
            "voice.doctor.aec.fix": "Turn it on now?",
            "voice.doctor.local": "Local voice when the internet voice fails",
            "voice.doctor.local.detail": "Without it, answers go to a notification when Edge TTS is down.",
            "voice.doctor.playerctl": "Media keys (playerctl)",
            "voice.doctor.playerctl.detail": "Without it, “pause the music” uses busctl.",
            "voice.doctor.playerctl.fix": "sudo apt install playerctl",
            "voice.doctor.keys": "Super+J and Super+Shift+J shortcuts",
            "voice.doctor.keys.detail": "Without them, use {slug} talk and {slug} stop.",
            "voice.doctor.keys.fix": "The installer adds them.",
            "voice.doctor.wake_pt": "“{name}” said the Portuguese way",
            "voice.doctor.wake_pt.detail": (
                "Only “Hey {name}” is recognized by the detector; the Portuguese name is found from the transcription."
            ),
            "voice.doctor.wake_pt.fix": "Train it once: scripts/train_wakeword.md",
            "voice.calibrate.echo": "I am measuring the echo of your speakers. Please stay quiet for a moment.",
            "voice.calibrate.call": "Now call my name.",
            "voice.calibrate.done": "Done. I am ready.",
            "voice.notify.title": "{name}",
            "voice.mode.off.what": "Changing the mode by voice is not available yet.",
            "voice.mode.off.fix": "Run: {slug} mode {mode}",
            "voice.app.off.what": "Changing an app's permission by voice is not available yet.",
            "voice.app.off.fix": "Run: {slug} apps",
            "voice.app.nowindow.what": "I don't know which {what} is open now.",
            "voice.app.nowindow.fix": "Open it and say it again, or run: {slug} apps",
            "voice.app.site": "site",
            "voice.app.app": "app",
        },
        "pt": {
            "voice.mic.waiting": "aberto, esperando “{name}”",
            "voice.mic.listening": "ouvindo você",
            "voice.mic.speaking": "falando",
            "voice.mic.working": "aberto, trabalhando",
            "voice.mic.muted": "fechado (jarvis mute off abre)",
            "voice.mic.loading": "carregando os modelos de voz",
            "voice.mic.missing": "nenhum microfone encontrado",
            "voice.mic.failed": "voz desligada: {detail}",
            "voice.mic.quiet": "{state}; horário de silêncio, responde por escrito",
            "voice.talk.muted.what": "O microfone está fechado.",
            "voice.talk.muted.fix": "Abra com: {slug} mute off",
            "voice.talk.off.what": "A voz não está pronta: {detail}",
            "voice.talk.off.fix": "Rode {slug} doctor para ver o que falta.",
            "voice.models.what": "Os modelos de voz estão faltando ou danificados: {files}.",
            "voice.models.fix": "Reinstale com: {slug} update (ou rode o instalador de novo).",
            "voice.parec.what": "O parec não está instalado, então o microfone não pode ser lido.",
            "voice.parec.fix": "Instale com: sudo apt install pulseaudio-utils",
            "voice.nomic.what": "Nenhum microfone encontrado (o de um fone Bluetooth só é usado em chamadas).",
            "voice.nomic.fix": "Ligue um microfone ou escolha um em Configurações > Som e rode {slug} doctor.",
            "voice.brain.failed": "Não consegui falar com o Claude: {what}",
            "voice.brain.crashed": "Algo deu errado com esse pedido; o {slug} doctor mostra mais.",
            "voice.run.failed": "Não deu certo: {reason}",
            "voice.doctor.voice": "Microfone, transcrição e voz",
            "voice.doctor.aec": "Cancelamento de eco para falar por cima do {name}",
            "voice.doctor.aec.detail": (
                "Sem ele, falar por cima do {name} só pausa com fone, depois da calibração da voz."
            ),
            "voice.doctor.aec.fix": "Ligar agora?",
            "voice.doctor.local": "Voz local quando a voz da internet falha",
            "voice.doctor.local.detail": "Sem ela, as respostas vão para uma notificação quando o Edge TTS cai.",
            "voice.doctor.playerctl": "Controle de mídia (playerctl)",
            "voice.doctor.playerctl.detail": "Sem ele, “pausa a música” usa o busctl.",
            "voice.doctor.playerctl.fix": "sudo apt install playerctl",
            "voice.doctor.keys": "Atalhos Super+J e Super+Shift+J",
            "voice.doctor.keys.detail": "Sem eles, use {slug} talk e {slug} stop.",
            "voice.doctor.keys.fix": "O instalador cria os dois.",
            "voice.doctor.wake_pt": "“{name}” dito em português",
            "voice.doctor.wake_pt.detail": (
                "O detector só reconhece “Hey {name}”; o nome em português vem da transcrição."
            ),
            "voice.doctor.wake_pt.fix": "Treine uma vez: scripts/train_wakeword.md",
            "voice.calibrate.echo": "Estou medindo o eco da sua caixa de som. Fique em silêncio um instante.",
            "voice.calibrate.call": "Agora chame o meu nome.",
            "voice.calibrate.done": "Pronto. Já posso te ouvir.",
            "voice.notify.title": "{name}",
            "voice.mode.off.what": "Mudar o modo pela voz ainda não está disponível.",
            "voice.mode.off.fix": "Rode: {slug} mode {mode}",
            "voice.app.off.what": "Mudar a permissão de um app pela voz ainda não está disponível.",
            "voice.app.off.fix": "Rode: {slug} apps",
            "voice.app.nowindow.what": "Não sei qual {what} está aberto agora.",
            "voice.app.nowindow.fix": "Abra e diga de novo, ou rode: {slug} apps",
            "voice.app.site": "site",
            "voice.app.app": "app",
        },
    },
)


def calibration_file(data_dir: Path) -> Path:
    return data_dir / "voice" / "calibration.json"


def online_voice(out: str, voices: dict[str, str]) -> tts.EdgeVoice | None:
    """edge-tts sends the text to Microsoft, so only text someone will hear goes there
    (plan 1091). The NULL backend plays to nobody (acceptance-3): the local voice, or the
    notification without one, keeps that text on the PC."""
    return None if out == "null" else tts.EdgeVoice(voices)


class LazyTranscriber:
    """Parakeet, loaded on first use; ``release`` frees it when voice.keep_model_loaded
    is false (about 0.9 GB; loading again took 1.6-22 s in the plan's tests)."""

    def __init__(self, model_dir: Path) -> None:
        self.model_dir = model_dir
        self._t: stt.Transcriber | None = None
        self._lock = threading.Lock()  # one load at a time (voice and capture may both ask)
        self.last_used = time.monotonic()

    @property
    def loaded(self) -> bool:
        return self._t is not None

    def load(self) -> stt.Transcriber:
        with self._lock:
            if self._t is None:
                self._t = stt.Transcriber(self.model_dir)
            return self._t

    def __call__(self, audio: np.ndarray) -> str:
        self.last_used = time.monotonic()
        t = self.load()  # a local reference: a release meanwhile does not break this decode
        try:
            return t(audio)
        finally:
            self.last_used = time.monotonic()

    def release(self) -> None:
        with self._lock:
            self._t = None

    def release_if_idle(self, idle: float) -> bool:
        """Free the model when it was not used for ``idle`` seconds. True when freed."""
        with self._lock:
            if self._t is None or time.monotonic() - self.last_used < idle:
                return False
            self._t = None
            return True


class ChunkTranscriber(Transcriber):
    """``ctx.backends.stt`` for capture (requests/capture.md): one chunk of s16le mono PCM to
    text with the same Parakeet as voice, run off the caller's loop."""

    def __init__(self, svc: VoiceSubsystem) -> None:
        self.svc = svc

    async def transcribe(self, pcm: bytes, *, rate: int, language: str | None = None) -> str:
        transcriber = self.svc.transcriber
        if transcriber is None:
            detail = i18n.t("voice.mic.loading") if self.svc.loading else (self.svc.problem or "-")
            raise errors.JarvisError(
                i18n.t("voice.talk.off.what", detail=detail), i18n.t("voice.talk.off.fix"), code="voice_off"
            )
        audio = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
        if rate != mic.RATE and audio.size:
            # shortcut: linear resampling, fine for speech-to-text; capture sends 16 kHz today.
            n = int(audio.size * mic.RATE / rate)
            audio = np.interp(np.linspace(0, audio.size - 1, n), np.arange(audio.size), audio).astype(np.float32)
        if audio.size < mic.RATE // 4:
            return ""
        # Parakeet detects the language itself; ``language`` is a hint it does not need.
        return await asyncio.get_running_loop().run_in_executor(None, transcriber, audio)


class VoiceAsk(AskChannel):
    """Questions of a voice request: spoken and shown with buttons (plan 553-554). A click
    or a spoken "sim"/"não" answers; nothing within ``question.timeout`` is "no"."""

    def __init__(self, svc: VoiceSubsystem) -> None:
        self.svc = svc

    async def ask(self, question: Question) -> Answer:
        said: asyncio.Future[str] = asyncio.get_running_loop().create_future()
        self.svc.open_question(said, question.options)
        try:
            self.svc.say_question(question.title)
            value = await ask.choose(
                question.title,
                ask.body_of(question),
                question.options,
                timeout=question.timeout,
                urgent=question.urgent,
                spoken=said,
            )
        finally:
            self.svc.close_question(said)
        return ask.answer_for(value, question.options)


class Notifier:
    """Desktop notifications for <show> parts and written answers (core loop)."""

    def __init__(self) -> None:
        self._n: Any = None

    async def show(self, title: str, body: str) -> None:
        try:
            if self._n is None:
                from desktop_notifier import DesktopNotifier

                self._n = DesktopNotifier(app_name=brand.NAME)
            await self._n.send(title=title, message=body)
        except Exception:
            log.warning("notification failed", exc_info=True)


class DaemonHost:
    """``VoiceHost`` over the daemon: hands work from the audio loop to the core loop."""

    def __init__(self, svc: VoiceSubsystem) -> None:
        self.svc = svc

    @property
    def ctx(self) -> DaemonContext:
        assert self.svc.ctx is not None
        return self.svc.ctx

    def _core(self, coro: Coroutine[Any, Any, Any]) -> Any:
        return asyncio.run_coroutine_threadsafe(coro, self.ctx.bus.loop)

    def submit(self, text: str, language: str) -> None:
        self._core(self.svc.submit(text, language))

    async def run(self, command: str, language: str) -> bool:
        fut = self._core(self.svc.run(command, language))
        return bool(await asyncio.wrap_future(fut))

    def post(self, event: Event) -> None:
        self.ctx.bus.post(event)

    def stop_request(self) -> None:
        self._core(self.svc.stop_current())

    def notify(self, title: str, body: str) -> None:
        self._core(self.svc.notifier.show(title, body))

    def heard(self, text: str, language: str, seconds: float, route: str) -> None:
        log.info("heard %.1f s (%s) -> %s", seconds, language, route)  # never the words (plan 2676)
        if route == "ignored":
            text = ""  # talk not meant for Jarvis is not kept (plan: "ignora o resto da conversa")
        self.ctx.bus.post(Heard(text=text, language=language, seconds=seconds, route=route))

    def wake(self, score: float, source: str) -> None:
        self.ctx.bus.post(WakeHeard(score=score, source=source))
        if not self.svc.in_call and not os.environ.get(brand.env("MIC_FILE")):  # recordings never touch the mixer
            self.svc.spawn_audio(self.svc.ducker.duck(in_call=self.svc.in_call))

    def idle(self) -> None:
        self.svc.spawn_audio(self.svc.ducker.restore())

    def in_call(self) -> bool:
        return self.svc.in_call

    def locked(self) -> bool:
        return self.svc.locked is not False  # not known yet counts as locked (plan 1115-1117)

    def quiet(self) -> bool:
        return self.svc.quiet()

    def answer(self, said: str) -> None:
        self.ctx.bus.loop.call_soon_threadsafe(self.svc.answer_question, said)


class VoiceSubsystem(Subsystem):
    name = "voice"

    def __init__(self) -> None:
        self.ctx: DaemonContext | None = None
        self.pipeline: Pipeline | None = None
        self.speaker: tts.Speaker | None = None
        self.microphone: mic.Microphone | None = None
        self.transcriber: LazyTranscriber | None = None
        self.notifier = Notifier()
        self.ducker = ducking.Ducker()
        self.names = NameCorrector()
        self.muted = False
        self.in_call = False
        # None: not known yet; requests wait and only sound commands run until the screen
        # saver or a ScreenLocked event answers (plan 1115-1117). start() sets it.
        self.locked: bool | None = False
        self.lock: ScreenLockWatch | None = None
        self.offer_open = False
        self.held: tuple[str, str] | None = None  # a request made while the screen was locked
        self.question: tuple[asyncio.Future[str], tuple[str, ...]] | None = None  # open voice question
        self.loading = False
        self.problem = ""  # one line for the status screen
        self.source: str | None = None
        self.aec_source: str | None = None
        self.loaded_at = 0.0
        self.load_seconds = 0.0
        self.window: tuple[str, str | None] | None = None  # active (app, site) for "este site"
        self._mic_watch: asyncio.Task[None] | None = None  # sound-server source events (audio loop)
        self._mic_check: asyncio.Task[None] | None = None
        self._mic_failures = 0
        self._mic_opened_at = 0.0
        self._unsubs: list[Any] = []
        self._tasks: set[asyncio.Task[Any]] = set()

    # ------------------------------------------------------------------ lifecycle

    async def start(self, ctx: DaemonContext) -> None:
        self.ctx = ctx
        ctx.commands.add("talk", self.on_talk)
        ctx.backends.register("stt", ChunkTranscriber(self))  # requests/capture.md
        # Questions of requests not born in a terminal (plan 553-554, requests/core.md 9).
        ctx.set_ask_channel(Origin.VOICE, lambda req: VoiceAsk(self))
        ctx.set_ask_channel(Origin.SCHEDULE, lambda req: ask.NotificationAsk())
        ctx.set_ask_channel(Origin.OFFER, lambda req: ask.NotificationAsk())
        bus = ctx.bus
        self._unsubs = [
            bus.subscribe(Say, self.on_say),
            bus.subscribe(StopRequested, self.on_stop),
            bus.subscribe(MuteRequested, self.on_mute),
            bus.subscribe(TalkRequested, self.on_talk_event),
            bus.subscribe(RequestStarted, self.on_request_started),
            bus.subscribe(RequestDone, self.on_request_done),
            bus.subscribe(ScreenLocked, self.on_locked),
            bus.subscribe((CallStarted, CallEnded), self.on_call),
            bus.subscribe(MicrophoneChanged, self.on_mic_changed),
            bus.subscribe((OfferMade, OfferReplied), self.on_offer),
            bus.subscribe(ModeRequested, self.on_mode),
            bus.subscribe(AppPermissionRequested, self.on_app_permission),
            bus.subscribe(ActiveWindowChanged, self.on_window),
        ]
        self.ducker.store = ctx.paths.state_dir / DUCKED_FILE
        self.spawn_audio(self.ducker.restore_leftovers())  # music a killed daemon left quiet
        self.loading = True
        self.spawn_audio(self._load())
        self._spawn_core(self._names_loop())
        self.locked = None
        self._spawn_core(self._watch_lock())

    async def stop(self) -> None:
        for unsub in self._unsubs:
            unsub()
        if self.lock is not None:
            await self.lock.stop()
        if self.ctx is not None and self.ctx.audio_loop.running:
            with contextlib.suppress(Exception):
                await self.ctx.audio_loop.run(self._shutdown(), timeout=3)
        for task in list(self._tasks):
            task.cancel()

    async def _shutdown(self) -> None:
        for task in (self._mic_watch, self._mic_check):
            if task is not None:
                task.cancel()
        if self.microphone is not None:
            self.microphone.close()
        if self.speaker is not None:
            await self.speaker.close()
        await self.ducker.restore()
        if self.pipeline is not None:
            self.pipeline.speculator.close()

    def spawn_audio(self, coro: Coroutine[Any, Any, Any]) -> None:
        assert self.ctx is not None
        try:
            self.ctx.audio_loop.submit(coro)
        except RuntimeError:
            log.warning("audio loop is not running")

    def _spawn_core(self, coro: Coroutine[Any, Any, Any]) -> None:
        task = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    # ------------------------------------------------------------------ loading (audio loop)

    def _models_dir(self) -> Path:
        assert self.ctx is not None
        return self.ctx.paths.models_dir

    async def _load(self) -> None:
        assert self.ctx is not None
        cfg = self.ctx.config
        d = self._models_dir()
        loop = asyncio.get_running_loop()
        t0 = time.monotonic()
        try:
            checks = await loop.run_in_executor(None, models.verify, d)
            bad = models.missing_required(checks)
            if bad:
                raise errors.JarvisError(
                    i18n.t("voice.models.what", files=", ".join(c.file.path for c in bad)),
                    i18n.t("voice.models.fix"),
                    code="voice_models",
                )
            self.transcriber = LazyTranscriber(d / models.PARAKEET_DIR)
            await loop.run_in_executor(None, self.transcriber.load)
            if not cfg.get("voice.keep_model_loaded"):
                self.spawn_audio(self._release_loop())
            pt_ok = await loop.run_in_executor(None, models.pt_wake_ok, d)
            if not pt_ok and (d / models.PT_WAKE_MODEL).exists():
                log.warning("%s ignored: its sha256 is not the pinned one", models.PT_WAKE_MODEL)
            wake_paths = [d / models.WAKE_DIR / "hey_jarvis.onnx"]
            if pt_ok:
                wake_paths.append(d / models.PT_WAKE_MODEL)
            wake_model = await loop.run_in_executor(None, wake.WakeModels, wake_paths)
            template = None
            if (d / models.TEMPLATES_DIR).is_dir():
                with contextlib.suppress(FileNotFoundError):
                    template = await loop.run_in_executor(
                        None, wake.TemplateDetector.from_dir, d / models.TEMPLATES_DIR
                    )
            local = None
            piper = d / models.PIPER_DIR
            if piper.is_dir():
                try:
                    local = await loop.run_in_executor(None, tts.LocalVoice, piper)
                except Exception:
                    log.warning("local voice failed to load", exc_info=True)
            calib = calibrate.Result.load(calibration_file(self.ctx.paths.data_dir))
            thresholds = Thresholds()
            gate = Gate()
            raw_gate = None  # no barge-in on the raw mic before calibration measured its echo
            if calib is not None:
                thresholds = Thresholds(answer=calib.answer_threshold, confirm=calib.confirm_threshold)
                gate = Gate(echo_rms=calib.echo_aec_rms)
                raw_gate = Gate(echo_rms=calib.echo_raw_rms)
            out = os.environ.get(brand.env("AUDIO_OUT"), "auto")
            self.speaker = tts.Speaker(
                tts.Player(backend=out, app_name=brand.AUDIO_CLIENT_NAME),
                online_voice(out, {"pt": str(cfg.get("voice.portuguese")), "en": str(cfg.get("voice.english"))}),
                local,
                notify=self._notify_from_audio,
            )
            self.pipeline = Pipeline(
                speech=vad.SpeechDetector(d / "silero_vad.onnx"),
                transcribe=self.transcriber,
                host=DaemonHost(self),
                wake_model=wake_model,
                barge=BargeDetector(vad.SpeechDetector(d / "silero_vad.onnx"), gate),
                raw_gate=raw_gate,
                speaker=self.speaker,
                names=self.names,
                prefix=stt.load_prefix(),
                thresholds=thresholds,
                follow_up=float(cfg.get("voice.follow_up_seconds")),
                template=template,
                transcript_wake=not pt_ok and template is None,
            )
            self.pipeline.offer_open = self.offer_open
            self.load_seconds = time.monotonic() - t0
            self.loaded_at = time.time()
            log.info("voice models loaded in %.1f s", self.load_seconds)
            self.problem = ""
        except errors.JarvisError as exc:
            self.problem = exc.what
            log.error("voice is off: %s", exc.what)
        except Exception as exc:
            self.problem = f"{type(exc).__name__}: {exc}"
            log.exception("voice failed to load")
        finally:
            self.loading = False
        if self.pipeline is not None and not os.environ.get(brand.env("MIC_FILE")):
            # Plug, unplug, a new default or a sound-server restart reopen the mic (plan 2654).
            self._mic_watch = asyncio.ensure_future(mic.watch_sources(self._mic_event))
        if self.pipeline is not None and not self.muted:
            await self._open_mic()

    async def _notify_from_audio(self, title: str, body: str) -> None:
        assert self.ctx is not None
        asyncio.run_coroutine_threadsafe(self.notifier.show(title, body), self.ctx.bus.loop)

    async def _release_loop(self) -> None:
        """voice.keep_model_loaded = false: free Parakeet when idle (plan: an option for PCs
        with little memory). It loads again on the next phrase."""
        while True:
            await asyncio.sleep(RELEASE_CHECK)
            if self.transcriber is not None and self.transcriber.release_if_idle(RELEASE_IDLE):
                log.info("speech-to-text model freed after %.0f s idle", RELEASE_IDLE)

    # ------------------------------------------------------------------ microphone (audio loop)

    async def _open_mic(self) -> None:
        if self.pipeline is None:
            return
        loop = asyncio.get_running_loop()
        pipeline = self.pipeline

        def on_block(raw: np.ndarray, aec: np.ndarray | None) -> None:
            loop.call_soon_threadsafe(pipeline.feed, raw, aec)

        def on_end() -> None:  # reader thread
            with contextlib.suppress(RuntimeError):  # the audio loop already closed (shutdown)
                loop.call_soon_threadsafe(self._mic_lost)

        if self.microphone is None:
            self.microphone = mic.Microphone(on_block, on_end=on_end)
        fixture = os.environ.get(brand.env("MIC_FILE"))
        try:
            if fixture:
                aec_file = os.environ.get(brand.env("AEC_FILE"))
                command = mic.file_mic_command(fixture)
                aec_cmd = mic.file_mic_command(aec_file) if aec_file else None
                self.source = f"file:{Path(fixture).name}"
                self.microphone.start(
                    self.source,
                    aec_source="aec" if aec_cmd else None,
                    command=lambda s: aec_cmd("") if (aec_cmd and s == "aec") else command(s),
                )
                return
            if not shutil.which("parec") and not shutil.which("pw-record"):
                raise errors.JarvisError(i18n.t("voice.parec.what"), i18n.t("voice.parec.fix"), code="voice_parec")
            sources, default_source, _sink = await mic.list_sources()
            configured = str(self.ctx.config.get("voice.microphone")) if self.ctx else "auto"
            chosen = mic.choose_source(sources, configured=configured, default=default_source, in_call=self.in_call)
            if chosen is None:
                raise errors.JarvisError(i18n.t("voice.nomic.what"), i18n.t("voice.nomic.fix"), code="voice_nomic")
            aec_source = mic.AEC_SOURCE if any(s.name == mic.AEC_SOURCE for s in sources) else None
            if self.microphone.open and self.microphone.source == chosen.name and self.aec_source == aec_source:
                self.problem = ""
                return  # the same microphone is still open: keep it (no gap in listening)
            self.aec_source = aec_source
            if self.speaker is not None:  # the filter removes only what plays through its sink
                sink = mic.AEC_SINK if self.aec_source else None
                await asyncio.get_running_loop().run_in_executor(None, self.speaker.player.route_to, sink)
            self.source = chosen.name
            self.microphone.start(chosen.name, aec_source=self.aec_source)
            self._mic_opened_at = time.monotonic()
            self.problem = ""
        except errors.JarvisError as exc:
            self.problem = exc.what
            log.warning("microphone: %s", exc.what)
        except Exception as exc:
            self.problem = f"{type(exc).__name__}: {exc}"
            log.exception("microphone failed to open")

    def _mic_event(self, delay: float = MIC_SETTLE) -> None:
        """Audio loop: something about the microphones changed; check again shortly."""
        if self._mic_check is None or self._mic_check.done():
            self._mic_check = asyncio.ensure_future(self._recheck_mic(delay))

    def _mic_lost(self) -> None:
        """Audio loop: the raw capture ended on its own (source removed, parec died)."""
        if time.monotonic() - self._mic_opened_at > MIC_STABLE:
            self._mic_failures = 0
        delay = MIC_RETRY[min(self._mic_failures, len(MIC_RETRY) - 1)]
        self._mic_failures += 1
        log.info("microphone capture ended; trying again in %.0f s", delay)
        self._mic_event(delay)

    def _mic_state(self) -> tuple[bool, str]:
        return (self.microphone is not None and self.microphone.open, self.source or "")

    async def _recheck_mic(self, delay: float) -> None:
        await asyncio.sleep(delay)
        if self.muted or self.pipeline is None or os.environ.get(brand.env("MIC_FILE")):
            return
        before = self._mic_state()
        await self._open_mic()
        after = self._mic_state()
        if after != before and self.ctx is not None:
            log.info("microphone %s", f"now {after[1]}" if after[0] else "missing")
            self.ctx.bus.post(MicrophoneChanged(available=after[0], name=after[1]))

    async def _close_mic(self) -> None:
        if self.microphone is not None:
            self.microphone.close()
        self.source = None

    # ------------------------------------------------------------------ core loop: requests and tools

    async def submit(self, text: str, language: str) -> None:
        assert self.ctx is not None
        if self.locked is not False:  # None: not known yet, so it waits like a locked screen
            # shortcut: one held request (the latest wins), kept in memory only; a queue if
            # people ask for several things while locked.
            self.held = (text, language)
            log.info("request held until the screen is unlocked")
            return
        try:
            await self.ctx.backends.brain.submit(text, origin=Origin.VOICE, language=language)
        except errors.JarvisError as exc:
            text = i18n.t("voice.brain.failed", what=exc.what)
            self.ctx.bus.post(Say(turn_id=None, text=text, language=i18n.language()))
        except Exception:
            log.exception("voice request failed")
            # a voice request never fails in silence (failure table, plan 2619-2684)
            self.ctx.bus.post(Say(turn_id=None, text=i18n.t("voice.brain.crashed"), language=i18n.language()))

    async def run(self, command: str, language: str) -> bool:
        from linux_jarvis import tools
        from linux_jarvis.tools import runtime

        req = RequestContext(origin=Origin.VOICE, language=language)
        with runtime.using_request(req):
            result = await tools.call("run", {"command": command, "changes": True, "timeout": RUN_TIMEOUT})
        if not result.ok:
            await self.notifier.show(i18n.t("voice.run.failed", reason=result.reason), "")
        return result.ok

    async def stop_current(self) -> None:
        assert self.ctx is not None
        current = self.ctx.current_request()
        if current is not None:
            current.cancel.cancel("voice")
        self.ctx.bus.post(StopRequested(source="voice"))

    # ------------------------------------------------------------------ questions (core loop)

    def open_question(self, said: asyncio.Future[str], options: tuple[str, ...]) -> None:
        self.question = (said, options)
        if self.pipeline is not None:
            self.pipeline.question_open = True

    def close_question(self, said: asyncio.Future[str]) -> None:
        if self.question is not None and self.question[0] is said:
            self.question = None
            if self.pipeline is not None:
                self.pipeline.question_open = False

    def answer_question(self, said: str) -> None:
        """A spoken "yes"/"no" (from the pipeline): picks the matching option, if any."""
        if self.question is None:
            return
        fut, options = self.question
        option = ask.option_for(said, options)
        if option is not None and not fut.done():
            fut.set_result(option)

    def say_question(self, text: str) -> None:
        """Speak the question, unless in quiet hours or without a voice (the notification
        shows it anyway)."""
        if self.speaker is None or self.quiet():
            return
        speaker = self.speaker
        self.spawn_audio(_call(lambda: speaker.say(text, i18n.language(), None)))

    def quiet(self) -> bool:
        if self.ctx is None:
            return False
        return quiet.is_quiet(str(self.ctx.config.get("voice.quiet_hours")))

    async def _names_loop(self) -> None:
        """Names of apps, people and projects from memory, for the name correction."""
        assert self.ctx is not None
        while True:
            if self.ctx.backends.is_built("memory"):
                try:
                    items = await self.ctx.backends.memory.recall("", kind=None, limit=500)
                    self.names.update({i.about for i in items if i.about})
                except Exception:
                    log.debug("names from memory failed", exc_info=True)
            await asyncio.sleep(NAMES_REFRESH)

    # ------------------------------------------------------------------ events (core loop)

    async def on_say(self, ev: Say) -> None:
        spoken, shown = tts.split_show(ev.text)
        if ev.show:
            shown.insert(0, ev.show)
        for part in shown:
            self._spawn_core(self.notifier.show(i18n.t("voice.notify.title"), part))
        if not spoken:
            return
        language = ev.language or stt.language_of(spoken)
        if self.quiet() or self.speaker is None:
            self._spawn_core(self.notifier.show(i18n.t("voice.notify.title"), spoken))
            return
        speaker = self.speaker
        self.spawn_audio(_call(lambda: speaker.say(spoken, language, ev.turn_id)))

    def on_stop(self, ev: StopRequested) -> None:
        self.held = None
        if ev.source == "voice" or self.pipeline is None:
            return  # the voice's own "para tudo" already stopped the speech
        pipeline = self.pipeline
        self.spawn_audio(_call(pipeline.stop))
        self.spawn_audio(self.ducker.restore())

    def on_mute(self, ev: MuteRequested) -> None:
        self.muted = ev.on
        self.spawn_audio(self._close_mic() if ev.on else self._open_mic())

    async def on_talk(self, req: Any, reply: Any) -> dict[str, Any]:
        if self.muted:
            raise errors.JarvisError(i18n.t("voice.talk.muted.what"), i18n.t("voice.talk.muted.fix"), code="muted")
        if self.pipeline is None:
            detail = i18n.t("voice.mic.loading") if self.loading else (self.problem or "-")
            raise errors.JarvisError(
                i18n.t("voice.talk.off.what", detail=detail), i18n.t("voice.talk.off.fix"), code="voice_off"
            )
        pipeline = self.pipeline
        self.spawn_audio(_call(pipeline.talk))
        return {"listening": True, "follow_up": pipeline.follow_up}

    def on_talk_event(self, ev: TalkRequested) -> None:
        if self.pipeline is not None and not self.muted:
            self.spawn_audio(_call(self.pipeline.talk))

    def on_request_started(self, ev: RequestStarted) -> None:
        if self.pipeline is not None:
            self.spawn_audio(_call(self.pipeline.request_started, ev.turn_id))

    def on_request_done(self, ev: RequestDone) -> None:
        if self.pipeline is None:
            return
        self.spawn_audio(_call(self.pipeline.request_done))
        self.spawn_audio(self._restore_after_speech())

    async def _restore_after_speech(self) -> None:
        if self.speaker is not None:
            await self.speaker.idle()
        await self.ducker.restore()

    def on_locked(self, ev: ScreenLocked) -> None:
        self._set_locked(ev.locked)

    def _set_locked(self, locked: bool) -> None:
        self.locked = locked
        if not locked and self.held is not None:
            held, self.held = self.held, None
            self._spawn_core(self.submit(*held))

    async def _watch_lock(self) -> None:
        """Ask org.gnome.ScreenSaver ourselves (as schedule does): without the watch
        subsystem nobody posts ``ScreenLocked``. The answer at start only fills a state
        nobody set yet; later changes always apply. When it cannot be asked (not GNOME,
        no session bus) the screen counts as unlocked, like schedule."""
        started = False

        def changed(locked: bool) -> None:
            if started or self.locked is None:
                self._set_locked(locked)

        self.lock = ScreenLockWatch(changed)
        await self.lock.start()
        started = True
        if self.locked is None:
            self._set_locked(False)

    def on_offer(self, ev: Event) -> None:
        self.offer_open = isinstance(ev, OfferMade)
        if self.pipeline is not None:
            self.pipeline.offer_open = self.offer_open

    async def on_mode(self, ev: ModeRequested) -> None:
        """A mode said aloud ("modo cauteloso"): policy tightens at once; a looser mode opens
        its confirmation (plan 2190-2191). Same path as ``jarvis mode``."""
        assert self.ctx is not None
        policy = self.ctx.policy
        if not isinstance(policy, PolicyControls):  # the stub policy (policy not running)
            await self.notifier.show(i18n.t("voice.mode.off.what"), i18n.t("voice.mode.off.fix", mode=ev.mode))
            return
        try:
            result = await policy.change_mode(Mode(ev.mode), seconds=ev.seconds)
        except errors.JarvisError as exc:
            await self.notifier.show(exc.what, exc.fix)
            return
        message = str(result.get("message") or "") if isinstance(result, dict) else ""
        if message:
            await self.notifier.show(i18n.t("voice.notify.title"), message)

    def on_window(self, ev: ActiveWindowChanged) -> None:
        self.window = (ev.app, ev.site)

    def _app_keys(self) -> tuple[list[str], list[str]]:
        """The [apps] and [sites] keys of apps.toml (read only; policy is its only writer)."""
        assert self.ctx is not None
        try:
            data = tomllib.loads(self.ctx.paths.apps_file.read_text(encoding="utf-8"))
        except (OSError, tomllib.TOMLDecodeError):
            return [], []
        apps, sites = data.get("apps", {}), data.get("sites", {})
        return (list(apps) if isinstance(apps, dict) else [], list(sites) if isinstance(sites, dict) else [])

    async def on_app_permission(self, ev: AppPermissionRequested) -> None:
        """ "Jarvis, bloqueia o WhatsApp" / "nunca olhe este site" (P5, plan 245, 330, 385).
        Policy tightens at once and opens its confirmation to loosen, as for ``jarvis apps``;
        voice never passes ``clicked``, so a video or another voice cannot free anything."""
        assert self.ctx is not None
        targets: list[tuple[str, bool]] = []
        if ev.name in (commands.HERE_SITE, commands.HERE_APP):
            site = ev.name == commands.HERE_SITE
            here = self.window[1 if site else 0] if self.window else None
            if not here:
                what = i18n.t("voice.app.site" if site else "voice.app.app")
                await self.notifier.show(i18n.t("voice.app.nowindow.what", what=what), i18n.t("voice.app.nowindow.fix"))
                return
            targets = [(here, site)]
        else:
            apps, sites = self._app_keys()
            if self.window:  # the open app and site count even before apps.toml lists them
                apps += [self.window[0]] if self.window[0] and self.window[0] not in apps else []
                sites += [self.window[1]] if self.window[1] and self.window[1] not in sites else []
            targets = commands.resolve_app(ev.name, apps, sites)
            if not targets:  # not an app we know: a normal request ("libera espaço no disco")
                await self.submit(ev.text, ev.language)
                return
        policy = self.ctx.policy
        if not isinstance(policy, PolicyControls):  # the stub policy (policy not running)
            await self.notifier.show(i18n.t("voice.app.off.what"), i18n.t("voice.app.off.fix"))
            return
        messages: list[str] = []
        for key, site in targets:
            try:
                result = await policy.change_app(key, AppPermission(ev.permission), site=site)
            except errors.JarvisError as exc:
                await self.notifier.show(exc.what, exc.fix)
                return
            message = str(result.get("message") or "") if isinstance(result, dict) else ""
            if message:
                messages.append(message)
        if messages:
            await self.notifier.show(i18n.t("voice.notify.title"), " ".join(messages))

    def on_call(self, ev: Event) -> None:
        self.in_call = isinstance(ev, CallStarted)
        if self.in_call:
            self.spawn_audio(self.ducker.restore())
        if not self.muted and self.pipeline is not None and not os.environ.get(brand.env("MIC_FILE")):
            self.spawn_audio(self._open_mic())  # a Bluetooth headset mic may be used only now

    def on_mic_changed(self, ev: MicrophoneChanged) -> None:
        if (ev.available, ev.name) == self._mic_state():
            return  # our own report (voice posts it after reopening)
        if not self.muted and self.pipeline is not None and not os.environ.get(brand.env("MIC_FILE")):
            self.spawn_audio(_call(self._mic_event))

    # ------------------------------------------------------------------ status and doctor

    def _state_text(self) -> str:
        p = self.pipeline
        if self.speaker is not None and self.speaker.speaking:
            return i18n.t("voice.mic.speaking")
        if p is not None and p.state.value in ("listening", "follow_up"):
            return i18n.t("voice.mic.listening")
        if p is not None and p.state.value == "working":
            return i18n.t("voice.mic.working")
        return i18n.t("voice.mic.waiting")

    def status(self) -> SubsystemStatus:
        if self.muted:
            value = StatusValue(i18n.t("voice.mic.muted"), Level.OFF)
        elif self.loading:
            value = StatusValue(i18n.t("voice.mic.loading"), Level.WARN)
        elif self.problem:
            return SubsystemStatus(
                Level.ERROR,
                self.problem,
                {"microphone": StatusValue(i18n.t("voice.mic.failed", detail=self.problem), Level.ERROR)},
            )
        elif self.microphone is None or not self.microphone.open:
            value = StatusValue(i18n.t("voice.mic.missing"), Level.WARN)
        else:
            text = self._state_text()
            if self.quiet():
                text = i18n.t("voice.mic.quiet", state=text)
            value = StatusValue(text, Level.OK)
        return SubsystemStatus(value.level if value.level is not Level.OFF else Level.OK, "", {"microphone": value})

    async def doctor_check(self) -> list[DoctorCheck]:
        d = self._models_dir()
        checks = await asyncio.get_running_loop().run_in_executor(None, models.verify, d)
        bad = models.missing_required(checks)
        out: list[DoctorCheck] = []
        if bad:
            out.append(
                DoctorCheck(
                    i18n.t("voice.doctor.voice"),
                    False,
                    i18n.t("voice.models.what", files=", ".join(c.file.path for c in bad)),
                    i18n.t("voice.models.fix"),
                )
            )
        elif not shutil.which("parec") and not os.environ.get(brand.env("MIC_FILE")):
            out.append(
                DoctorCheck(i18n.t("voice.doctor.voice"), False, i18n.t("voice.parec.what"), i18n.t("voice.parec.fix"))
            )
        elif self.problem:
            out.append(DoctorCheck(i18n.t("voice.doctor.voice"), False, self.problem, i18n.t("voice.talk.off.fix")))
        else:
            out.append(DoctorCheck(i18n.t("voice.doctor.voice"), True))
        has_aec = self.aec_source is not None
        out.append(
            DoctorCheck(
                i18n.t("voice.doctor.aec"),
                has_aec,
                "" if has_aec else i18n.t("voice.doctor.aec.detail"),
                "" if has_aec else i18n.t("voice.doctor.aec.fix"),
                fixable=not has_aec,
            )
        )
        local_ok = all(c.ok for c in checks if c.file.path.startswith(models.PIPER_DIR))
        out.append(
            DoctorCheck(i18n.t("voice.doctor.local"), local_ok, "" if local_ok else i18n.t("voice.doctor.local.detail"))
        )
        pt_ok = await asyncio.get_running_loop().run_in_executor(None, models.pt_wake_ok, d)
        pt_ok = pt_ok or (d / models.TEMPLATES_DIR).is_dir()
        out.append(
            DoctorCheck(
                i18n.t("voice.doctor.wake_pt"),
                pt_ok,
                "" if pt_ok else i18n.t("voice.doctor.wake_pt.detail"),
                "" if pt_ok else i18n.t("voice.doctor.wake_pt.fix"),
            )
        )
        has_playerctl = shutil.which("playerctl") is not None
        out.append(
            DoctorCheck(
                i18n.t("voice.doctor.playerctl"),
                has_playerctl,
                "" if has_playerctl else i18n.t("voice.doctor.playerctl.detail"),
                "" if has_playerctl else i18n.t("voice.doctor.playerctl.fix"),
            )
        )
        try:
            keys = await asyncio.get_running_loop().run_in_executor(None, hotkeys.installed)
        except Exception:
            keys = False
        out.append(
            DoctorCheck(
                i18n.t("voice.doctor.keys"),
                keys,
                "" if keys else i18n.t("voice.doctor.keys.detail"),
                "" if keys else i18n.t("voice.doctor.keys.fix"),
            )
        )
        return out

    async def fix(self, check: str) -> DoctorCheck:
        """Only the echo-cancel source can be fixed here (jarvis doctor asks first)."""
        if check != i18n.t("voice.doctor.aec") or self.source is None or self.source.startswith("file:"):
            return DoctorCheck(check, False, "no automatic fix")
        import pulsectl_asyncio

        try:
            async with pulsectl_asyncio.PulseAsync(brand.AUDIO_CLIENT_NAME) as pulse:
                info: Any = await pulse.server_info()
                await mic.load_aec(pulse, self.source, info.default_sink_name)
        except Exception as exc:
            return DoctorCheck(check, False, f"{type(exc).__name__}: {exc}")
        self.spawn_audio(self._open_mic())
        return DoctorCheck(check, True)

    # ------------------------------------------------------------------ calibration (code only this wave)

    def calibration_texts(self) -> dict[str, str]:
        return {k: i18n.t(f"voice.calibrate.{k}") for k in ("echo", "call", "done")}


async def _call(fn: Any, *args: Any) -> None:
    """Run a plain function as a coroutine on the loop it is submitted to."""
    fn(*args)


def create() -> Subsystem:
    return VoiceSubsystem()
