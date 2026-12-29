"""The voice subsystem inside a daemon context: status, talk, mute, Say and doctor (no models)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from pathlib import Path

import numpy as np
import pytest

from linux_jarvis import errors
from linux_jarvis.audio import service
from linux_jarvis.config import Config
from linux_jarvis.core.events import EventBus, GLibLoop, MuteRequested, Say, ThreadLoop
from linux_jarvis.paths import Paths
from linux_jarvis.policy.types import Category, StubPolicy
from linux_jarvis.server import CommandRegistry
from linux_jarvis.subsystem import DaemonContext, Level
from tests.fakes import fake_backends

SHOWN: list[tuple[str, str]] = []


@pytest.fixture(autouse=True)
def no_real_notifications(monkeypatch: pytest.MonkeyPatch) -> None:
    """Never reach the live desktop's notification server from tests."""
    SHOWN.clear()

    async def show(self: service.Notifier, title: str, body: str) -> None:
        SHOWN.append((title, body))

    monkeypatch.setattr(service.Notifier, "show", show)


class FakeLockWatch:
    """org.gnome.ScreenSaver stand-in: answers ``answer`` once ``gate`` is set."""

    answer: bool | None = False
    gate: asyncio.Event | None = None

    def __init__(self, on_change: Callable[[bool], None]) -> None:
        self.on_change = on_change

    async def start(self) -> None:
        if FakeLockWatch.gate is not None:
            await FakeLockWatch.gate.wait()
        if FakeLockWatch.answer is not None:
            self.on_change(FakeLockWatch.answer)

    async def stop(self) -> None:
        pass


@pytest.fixture(autouse=True)
def no_real_screensaver(monkeypatch: pytest.MonkeyPatch) -> None:
    """Never ask the live desktop's screen saver from tests."""
    FakeLockWatch.answer, FakeLockWatch.gate = False, None
    monkeypatch.setattr(service, "ScreenLockWatch", FakeLockWatch)


@pytest.fixture
async def ctx(jpaths: Paths) -> AsyncIterator[DaemonContext]:
    bus = EventBus(asyncio.get_running_loop())
    audio = ThreadLoop("audio").start()
    c = DaemonContext(
        paths=jpaths,
        config=Config.load(jpaths.config_file),
        bus=bus,
        commands=CommandRegistry(),
        glib=GLibLoop(),
        audio_loop=audio,
        backends=fake_backends(),
    )
    yield c
    audio.stop()


async def started(ctx: DaemonContext) -> service.VoiceSubsystem:
    svc = service.create()
    assert isinstance(svc, service.VoiceSubsystem)
    await svc.start(ctx)
    for _ in range(300):
        if not svc.loading:
            break
        await asyncio.sleep(0.01)
    return svc


async def test_missing_models_are_reported_with_a_fix(ctx: DaemonContext) -> None:
    svc = await started(ctx)
    st = svc.status()
    assert st.level is Level.ERROR and "voice models are missing" in st.summary
    assert "silero_vad.onnx" in st.summary
    checks = await svc.doctor_check()
    first = checks[0]
    assert not first.ok and "update" in first.fix
    names = [c.name for c in checks]
    assert any("Echo cancelling" in n for n in names) and any("Super+J" in n for n in names)
    with pytest.raises(errors.JarvisError) as err:
        await svc.on_talk(None, None)
    assert err.value.code == "voice_off" and "doctor" in err.value.fix
    assert ctx.commands.get("talk") is not None
    await svc.stop()


async def test_mute_closes_and_talk_refuses_while_muted(ctx: DaemonContext) -> None:
    svc = await started(ctx)
    ctx.bus.post(MuteRequested(on=True))
    await ctx.bus.drain()
    assert svc.muted and svc.status().rows["microphone"].level is Level.OFF
    with pytest.raises(errors.JarvisError) as err:
        await svc.on_talk(None, None)
    assert err.value.code == "muted" and "mute off" in err.value.fix
    await svc.stop()


async def test_say_without_voice_goes_to_a_notification_and_show_is_never_spoken(ctx: DaemonContext) -> None:
    svc = await started(ctx)
    shown = SHOWN
    ctx.bus.post(Say(turn_id=1, text="Pronto. <show>https://example.com/doc</show>", language="pt"))
    await ctx.bus.drain()
    await asyncio.sleep(0.05)
    assert ("Jarvis", "https://example.com/doc") in shown and ("Jarvis", "Pronto.") in shown
    await svc.stop()


async def test_quiet_hours_answer_in_writing(ctx: DaemonContext) -> None:
    ctx.config.set("voice.quiet_hours", "00:00-23:59")
    svc = await started(ctx)
    assert svc.quiet()
    ctx.config.set("voice.quiet_hours", "")
    assert not svc.quiet()
    await svc.stop()


async def test_offer_events_open_and_close_the_offer_answers(ctx: DaemonContext) -> None:
    from linux_jarvis.core.events import OfferMade, OfferReplied

    svc = await started(ctx)
    svc.on_offer(OfferMade(offer_id=3, kind="tip", text="-"))
    assert svc.offer_open
    svc.on_offer(OfferReplied(offer_id=3, reply="ignored"))
    assert not svc.offer_open
    await svc.stop()


async def test_request_made_while_locked_waits_for_the_unlock(
    ctx: DaemonContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    from linux_jarvis.core.events import ScreenLocked, StopRequested

    sent: list[str] = []

    class Brain:
        async def submit(self, text: str, **kw: object) -> None:
            sent.append(text)

    svc = await started(ctx)
    monkeypatch.setattr(ctx.backends, "brain", Brain(), raising=False)
    svc.on_locked(ScreenLocked(locked=True))
    await svc.submit("abre o terminal", "pt")
    assert sent == [] and svc.held == ("abre o terminal", "pt")
    svc.on_locked(ScreenLocked(locked=False))
    await asyncio.sleep(0.05)
    assert sent == ["abre o terminal"] and svc.held is None
    svc.on_locked(ScreenLocked(locked=True))
    await svc.submit("abre o editor", "pt")
    svc.on_stop(StopRequested(source="voice"))
    svc.on_locked(ScreenLocked(locked=False))
    await asyncio.sleep(0.05)
    assert sent == ["abre o terminal"]  # "para" dropped the held request
    await svc.stop()


async def test_requests_wait_until_the_lock_state_is_known(ctx: DaemonContext) -> None:
    """Without the watch subsystem nobody posts ScreenLocked: voice asks the screen saver
    itself, and until it answers a request waits as if the screen were locked."""
    sent: list[str] = []

    class Brain:
        async def submit(self, text: str, **kw: object) -> None:
            sent.append(text)

    FakeLockWatch.gate = asyncio.Event()
    svc = await started(ctx)
    ctx.backends.brain = Brain()  # type: ignore[assignment]
    assert svc.locked is None and service.DaemonHost(svc).locked()
    await svc.submit("abre o terminal", "pt")
    assert sent == [] and svc.held == ("abre o terminal", "pt")
    FakeLockWatch.gate.set()  # the screen saver says: unlocked
    await asyncio.sleep(0.05)
    assert svc.locked is False and sent == ["abre o terminal"]
    await svc.stop()


async def test_cannot_ask_the_screen_saver_counts_as_unlocked_and_events_still_win(ctx: DaemonContext) -> None:
    from linux_jarvis.core.events import ScreenLocked

    FakeLockWatch.answer, FakeLockWatch.gate = None, asyncio.Event()  # not GNOME: no answer
    svc = await started(ctx)
    svc.on_locked(ScreenLocked(locked=True))  # watch said "locked" first
    FakeLockWatch.gate.set()
    await asyncio.sleep(0.05)
    assert svc.locked is True  # the late "cannot ask" does not unlock
    await svc.stop()


async def test_a_request_that_crashes_is_said_not_silent(ctx: DaemonContext) -> None:
    said: list[str] = []
    ctx.bus.subscribe(Say, lambda ev: said.append(ev.text))

    class Brain:
        async def submit(self, text: str, **kw: object) -> None:
            raise RuntimeError("boom")

    svc = await started(ctx)
    ctx.backends.brain = Brain()  # type: ignore[assignment]
    await svc.submit("abre o terminal", "pt")
    await ctx.bus.drain()
    assert any("went wrong" in t and "doctor" in t for t in said), said
    await svc.stop()


async def test_voice_request_goes_to_claude_with_origin_and_language(ctx: DaemonContext) -> None:
    from linux_jarvis.policy.types import Origin

    got: list[tuple[str, dict[str, object]]] = []

    class Brain:
        async def submit(self, text: str, **kw: object) -> None:
            got.append((text, kw))

    svc = await started(ctx)
    ctx.backends.brain = Brain()  # type: ignore[assignment]
    await svc.submit("abre o terminal", "pt")
    assert got == [("abre o terminal", {"origin": Origin.VOICE, "language": "pt"})]
    assert type(got[0][1]["origin"]) is Origin  # the enum, not its plain value
    await svc.stop()


async def test_stt_slot_and_ask_channels_are_installed(ctx: DaemonContext) -> None:
    from linux_jarvis.audio.api import Transcriber
    from linux_jarvis.audio.ask import NotificationAsk
    from linux_jarvis.policy.types import NoAskChannel, Origin, RequestContext

    svc = await started(ctx)
    assert isinstance(ctx.backends.stt, service.ChunkTranscriber) and isinstance(ctx.backends.stt, Transcriber)
    assert isinstance(ctx.ask_channel(RequestContext(origin=Origin.VOICE)), service.VoiceAsk)
    assert isinstance(ctx.ask_channel(RequestContext(origin=Origin.SCHEDULE)), NotificationAsk)
    assert isinstance(ctx.ask_channel(RequestContext(origin=Origin.OFFER)), NotificationAsk)
    assert isinstance(ctx.ask_channel(RequestContext(origin=Origin.CLI)), NoAskChannel)  # CLI asks in its terminal
    await svc.stop()


async def test_chunk_transcriber_refuses_until_the_model_is_loaded(ctx: DaemonContext) -> None:
    from linux_jarvis.audio.service import ChunkTranscriber

    svc = await started(ctx)
    stt = ChunkTranscriber(svc)
    with pytest.raises(errors.JarvisError):
        await stt.transcribe(b"\0\0" * 16000, rate=16000)
    svc.transcriber = lambda audio: f"{audio.size} samples"  # type: ignore[assignment]
    assert await stt.transcribe(b"\0\0" * 8000, rate=8000) == "16000 samples"
    assert await stt.transcribe(b"\0\0" * 100, rate=16000) == ""
    await svc.stop()


async def test_direct_command_runs_through_the_run_tool(ctx: DaemonContext) -> None:
    from linux_jarvis.tools import runtime
    from tests import fakes

    runtime.install(ctx)
    fakes.calls.clear()
    svc = await started(ctx)
    assert not await svc.run("wpctl set-volume @DEFAULT_AUDIO_SINK@ 10%-", "pt")  # deny-by-default stub
    assert SHOWN and "did not work" in SHOWN[0][0] and not [c for c in fakes.calls if c[0] == "shell.run"]
    assert ("memory.recall", "") in fakes.calls  # names for the transcription come from memory
    ctx.set_policy(StubPolicy(allow={Category.READ, Category.OPEN, Category.EDIT}))
    ok = await svc.run("wpctl set-volume @DEFAULT_AUDIO_SINK@ 10%-", "pt")
    assert ok and ("shell.run", "wpctl set-volume @DEFAULT_AUDIO_SINK@ 10%-") in fakes.calls
    action = ctx.policy.calls[-1]  # type: ignore[attr-defined]
    assert action.tool == "run" and action.category is Category.EDIT
    runtime.install(None)
    await svc.stop()


async def test_mode_by_voice_goes_through_policy_or_says_it_is_not_there(ctx: DaemonContext) -> None:
    from linux_jarvis.audio.events import ModeRequested
    from linux_jarvis.policy.types import Mode

    svc = await started(ctx)
    ctx.bus.post(ModeRequested(mode="careful"))  # stub policy: no way to change the mode
    await ctx.bus.drain()
    assert SHOWN[-1] == ("Changing the mode by voice is not available yet.", "Run: jarvis mode careful")

    asked: list[Mode] = []

    class Engine(StubPolicy):  # PolicyControls: the three changes only the real engine has
        async def change_mode(self, mode: Mode, **kw: object) -> dict[str, object]:
            asked.append(mode)
            return {"message": "Mode: careful, from now on."}

        async def change_app(self, *a: object, **kw: object) -> dict[str, object]:
            return {}

        async def approve_list(self, *a: object, **kw: object) -> str | None:
            return None

    ctx.set_policy(Engine())
    ctx.bus.post(ModeRequested(mode="careful"))
    await ctx.bus.drain()
    assert asked == [Mode.CAREFUL] and SHOWN[-1] == ("Jarvis", "Mode: careful, from now on.")
    await svc.stop()


async def test_ignored_talk_keeps_no_words(ctx: DaemonContext) -> None:
    from linux_jarvis.audio.events import Heard

    svc = await started(ctx)
    got: list[Heard] = []
    ctx.bus.subscribe(Heard, got.append)
    host = service.DaemonHost(svc)
    host.heard("conversa da sala", "pt", 1.2, "ignored")
    host.heard("abre o terminal", "pt", 1.0, "request")
    await ctx.bus.drain()
    assert [(h.text, h.route) for h in got] == [("", "ignored"), ("abre o terminal", "request")]
    assert "abre o terminal" not in repr(got[1])
    await svc.stop()


def test_model_is_freed_only_after_idle(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from linux_jarvis.audio import stt

    monkeypatch.setattr(stt, "Transcriber", lambda d: lambda audio: "ok")
    t = service.LazyTranscriber(tmp_path)
    assert t(np.zeros(10, np.float32)) == "ok" and t.loaded
    assert not t.release_if_idle(60) and t.loaded
    t.last_used -= 61
    assert t.release_if_idle(60) and not t.loaded
    assert t(np.zeros(10, np.float32)) == "ok" and t.loaded  # loads again on the next phrase


def test_portuguese_wake_model_loads_only_with_the_pinned_hash(tmp_path: Path) -> None:
    from linux_jarvis.audio import models

    path = tmp_path / models.PT_WAKE_MODEL
    path.parent.mkdir(parents=True)
    path.write_bytes(b"not a model")
    assert not models.pt_wake_ok(tmp_path)  # nothing pinned yet: never loaded
    assert not models.pt_wake_ok(tmp_path, pinned="0" * 64)
    assert models.pt_wake_ok(tmp_path, pinned=models.sha256(path))


# ------------------------------------------------------------------ permissions by voice (P5)


class ControlsEngine(StubPolicy):
    """PolicyControls: records changes like the real engine's ``change_app``/``change_mode``."""

    def __init__(self) -> None:
        super().__init__()
        self.apps: list[tuple[str, object, bool]] = []
        self.modes: list[tuple[object, object]] = []

    async def change_mode(self, mode: object, **kw: object) -> dict[str, object]:
        self.modes.append((mode, kw.get("seconds")))
        return {"message": "Mode changed."}

    async def change_app(self, name: str, permission: object, **kw: object) -> dict[str, object]:
        assert not kw.get("clicked")  # a voice never counts as the click that loosens
        self.apps.append((name, permission, bool(kw.get("site"))))
        return {"message": f"{name}: {permission}."}

    async def approve_list(self, *a: object, **kw: object) -> str | None:
        return None


async def test_app_and_site_permissions_by_voice_go_through_policy(
    ctx: DaemonContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    from linux_jarvis.audio import commands
    from linux_jarvis.audio.events import AppPermissionRequested, ModeRequested
    from linux_jarvis.core.events import ActiveWindowChanged
    from linux_jarvis.policy.types import AppPermission, Mode

    ctx.paths.apps_file.parent.mkdir(parents=True, exist_ok=True)
    ctx.paths.apps_file.write_text('[apps]\nwhatsapp = "on_request"\n"org.gnome.Nautilus" = "allowed"\n')
    svc = await started(ctx)
    asked: list[str] = []

    async def submit(text: str, language: str) -> None:
        asked.append(text)

    monkeypatch.setattr(svc, "submit", submit)
    ctx.bus.post(AppPermissionRequested(name="whatsapp", permission="blocked", text="bloqueia o WhatsApp"))
    await ctx.bus.drain()
    assert SHOWN[-1][0] == "Changing an app's permission by voice is not available yet."  # stub policy

    engine = ControlsEngine()
    ctx.set_policy(engine)
    ctx.bus.post(ActiveWindowChanged(app="firefox", title="Banco", window_id="1", site="www.meubanco.com.br"))
    ctx.bus.post(AppPermissionRequested(name="whats app", permission="blocked", text="bloqueia o WhatsApp"))
    ctx.bus.post(AppPermissionRequested(name=commands.HERE_SITE, permission="blocked", text="nunca olhe este site"))
    ctx.bus.post(AppPermissionRequested(name="espaco no disco", permission="allowed", text="libera espaço no disco"))
    ctx.bus.post(ModeRequested(mode="auto", seconds=3600.0))
    await ctx.bus.drain()
    assert engine.apps == [
        ("whatsapp", AppPermission.BLOCKED, False),
        ("www.meubanco.com.br", AppPermission.BLOCKED, True),
    ]
    assert asked == ["libera espaço no disco"]  # not an app: a normal request for Claude
    assert engine.modes == [(Mode.AUTO, 3600.0)]
    await svc.stop()


# ------------------------------------------------------------------ the microphone comes back (plan 2654)


class FakeMicrophone:
    def __init__(self) -> None:
        self.source: str | None = None
        self.alive = False
        self.starts: list[str] = []

    @property
    def open(self) -> bool:
        return self.alive

    def start(self, source: str, *, aec_source: str | None = None) -> None:
        self.source, self.alive = source, True
        self.starts.append(source)

    def close(self) -> None:
        self.source, self.alive = None, False


async def test_microphone_reopens_when_a_source_appears_or_the_capture_ends(
    ctx: DaemonContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    from linux_jarvis.audio import mic
    from linux_jarvis.core.events import MicrophoneChanged

    svc = await started(ctx)
    sources: list[mic.Source] = []

    async def list_sources() -> tuple[list[mic.Source], str | None, str | None]:
        return list(sources), None, None

    monkeypatch.setattr(service.mic, "list_sources", list_sources)
    monkeypatch.setattr(service.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(service, "MIC_RETRY", (0.0,))
    changes: list[MicrophoneChanged] = []
    ctx.bus.subscribe(MicrophoneChanged, changes.append)
    fake = FakeMicrophone()
    svc.microphone = fake  # type: ignore[assignment]
    svc.pipeline = object()  # type: ignore[assignment]

    await svc._recheck_mic(0)  # started with no microphone
    assert svc.problem and not fake.open

    sources.append(mic.Source("alsa_input.usb"))  # plugged in: the sound server sends "source new"
    svc._mic_event(0)
    assert svc._mic_check is not None
    await svc._mic_check
    await ctx.bus.drain()
    assert fake.starts == ["alsa_input.usb"] and not svc.problem
    assert [(c.available, c.name) for c in changes] == [(True, "alsa_input.usb")]

    svc._mic_event(0)  # another event, same microphone: it stays open, no gap
    await svc._mic_check
    assert fake.starts == ["alsa_input.usb"]

    fake.alive = False  # parec ended on its own (PipeWire restarted)
    svc._mic_lost()
    await svc._mic_check
    assert fake.starts == ["alsa_input.usb", "alsa_input.usb"] and fake.open
    svc.pipeline = None
    await svc.stop()


async def test_watch_sources_reports_new_and_removed_sources(monkeypatch: pytest.MonkeyPatch) -> None:
    import sys
    from types import SimpleNamespace

    from linux_jarvis.audio import mic

    seen: list[str] = []

    class FakePulse:
        def __init__(self, *a: object, **kw: object) -> None:
            pass

        async def __aenter__(self) -> FakePulse:
            return self

        async def __aexit__(self, *exc: object) -> None:
            return None

        def subscribe_events(self, *masks: object) -> object:
            async def gen() -> AsyncIterator[SimpleNamespace]:
                for facility, t in (
                    ("source", "new"),
                    ("source", "change"),
                    ("server", "change"),
                    ("source", "remove"),
                ):
                    yield SimpleNamespace(facility=facility, t=t)
                raise ConnectionError("sound server restarted")

            return gen()

    monkeypatch.setitem(sys.modules, "pulsectl_asyncio", SimpleNamespace(PulseAsync=FakePulse))

    def on_change() -> None:
        seen.append("check")
        if len(seen) >= 5:
            raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await mic.watch_sources(on_change, retry=(0.0,))
    # connect, new, server change, remove (a volume "change" is skipped), then reconnect
    assert len(seen) == 5


def test_nothing_goes_to_edge_tts_when_nobody_listens() -> None:
    # acceptance-3: with JARVIS_AUDIO_OUT=null every answer still went to Microsoft.
    voices = {"pt": "pt-BR-AntonioNeural", "en": "en-GB-RyanNeural"}
    assert service.online_voice("null", voices) is None
    assert service.online_voice("auto", voices) is not None
