"""What the steps measure against: the real hardware and services, or their stand-ins.

Real (the user runs the kit):
  * microphone and speaker: ``audio.mic.Microphone`` (parec, or pw-record when parec is
    missing) and ``audio.tts.EdgeVoice`` + ``Player`` (into the echo-cancel sink when loaded);
  * Claude: ``core.brain.AcpBrain`` over the user's ``claude-agent-acp`` and login;
  * windows: the ``look`` tool over ``desktop.backend.DesktopImpl``, under a policy that
    allows reads only and refuses what apps.toml blocks. Nothing is written to apps.toml;
  * memory: a private copy of the user's memory, opened with ``memory.store.open_core``.

``--simulate``: fixture recordings (tests/audio/make_fixtures.py), the fake ACP adapter
(tests/unit/core/fake_adapter.py, the same ACP path), a fake desktop behind the same
``look`` tool, and the local Piper voice instead of edge-tts (no network).
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import queue
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
import tomllib
from collections.abc import AsyncIterator, Callable, Iterator
from dataclasses import dataclass, field
from itertools import cycle, islice
from pathlib import Path
from typing import Any, Protocol

import numpy as np

from linux_jarvis.audio import mic, models, stt, tts, vad, wake
from linux_jarvis.paths import Paths
from linux_jarvis.policy.types import (
    Action,
    AppPermission,
    Category,
    Decision,
    Origin,
    PolicyEngine,
    RequestContext,
    StubPolicy,
    Verdict,
)

ROOT = Path(__file__).resolve().parents[2]
FAKE_ADAPTER = ROOT / "tests" / "unit" / "core" / "fake_adapter.py"
RESEARCH_CACHE = Path(os.environ.get("JARVIS_RESEARCH_CACHE", Path.home() / ".cache" / "jarvis-research-da"))
FIXTURES = Path(os.environ.get("JARVIS_AUDIO_FIXTURES", Path.home() / ".cache" / "linux-jarvis" / "test-audio"))


def work_paths(root: Path) -> Paths:
    """A private home for the kit's own files (logs, memory copy, adapter cwd)."""
    return Paths(root / "config", root / "data", root / "state", root / "run").ensure()


# --------------------------------------------------------------------------- scripts

#: What the user reads aloud. Word error is measured against these exact texts.
CALLS = (("Jarvis", "pt"), ("Ei, Jarvis", "pt"), ("Hey Jarvis", "en"))
REQUESTS = (
    ("Abre o editor de texto e escreve uma lista de compras.", "pt"),
    ("Quais reuniões eu tenho amanhã de manhã?", "pt"),
    ("Manda um e-mail para a Ana dizendo que vou me atrasar.", "pt"),
    ("Procura o arquivo do contrato na pasta de documentos.", "pt"),
    ("Me lembra de ligar para o dentista às três da tarde.", "pt"),
    ("Resume a última mensagem do Slack.", "pt"),
    ("Abre o Gmail e mostra os e-mails não lidos.", "pt"),
    ("Qual é a previsão do tempo para hoje em São Paulo?", "pt"),
    ("Cria uma pasta chamada projetos na área de trabalho.", "pt"),
    ("Desliga o Wi-Fi e liga de novo.", "pt"),
    ("Open the text editor and write a shopping list.", "en"),
    ("What meetings do I have tomorrow morning?", "en"),
    ("Send an email to Ana saying I will be late.", "en"),
    ("Find the contract file in my documents folder.", "en"),
    ("Remind me to call the dentist at three in the afternoon.", "en"),
    ("Summarize the last Slack message.", "en"),
    ("Open Gmail and show me the unread emails.", "en"),
    ("What is the weather forecast for today in London?", "en"),
    ("Create a folder called projects on the desktop.", "en"),
    ("Turn the Wi-Fi off and on again.", "en"),
)
#: (text, language, the direct command it must become: audio.commands.Do value)
COMMANDS = (
    ("Abaixa o volume", "pt", "volume_down"),
    ("Aumenta o volume", "pt", "volume_up"),
    ("Pausa a música", "pt", "media_pause"),
    ("Próxima música", "pt", "media_next"),
    ("Trava a tela", "pt", "lock"),
    ("Para tudo", "pt", "stop"),
    ("Volume down", "en", "volume_down"),
    ("Pause the music", "en", "media_pause"),
    ("Next song", "en", "media_next"),
    ("Lock the screen", "en", "lock"),
)
BARGE_REPLY = (
    "Claro. Vou abrir o editor de texto agora e escrever a lista de compras para você. "
    "Depois eu salvo o arquivo na sua pasta de documentos e te aviso quando terminar."
)
BARGE_SAY = "Para"
CLAUDE_PROMPTS = (
    ("Em uma frase: o que é um arquivo .deb?", "pt"),
    ("Qual é a capital da Austrália?", "pt"),
    ("Me dá uma dica curta para dormir melhor.", "pt"),
    ("Quanto é 15% de 240?", "pt"),
    ("Explique em uma frase o que é o GNOME.", "pt"),
    ("Qual a diferença entre RAM e disco, em uma frase?", "pt"),
    ("Sugira um nome para uma pasta de fotos de viagem.", "pt"),
    ("Traduza para o inglês: bom dia, tudo bem?", "pt"),
    ("Quantos dias tem um ano bissexto?", "pt"),
    ("Diga uma frase motivadora curta.", "pt"),
    ("In one sentence, what is Wayland?", "en"),
    ("What is the boiling point of water in Fahrenheit?", "en"),
    ("Give me a short tip to focus better.", "en"),
    ("What is 12 times 13?", "en"),
    ("In one sentence, what does sudo do?", "en"),
    ("Suggest a name for a folder of invoices.", "en"),
    ("Translate to Portuguese: see you tomorrow.", "en"),
    ("How many minutes are in a day?", "en"),
    ("What is a PDF, in one sentence?", "en"),
    ("Say a short friendly greeting.", "en"),
)
TTS_SENTENCES = (
    ("Claro, já abri o editor de texto.", "pt"),
    ("Você tem duas reuniões amanhã de manhã.", "pt"),
    ("Mandei o e-mail para a Ana.", "pt"),
    ("Achei o contrato na pasta de documentos.", "pt"),
    ("Vou te lembrar às três da tarde.", "pt"),
    ("A última mensagem do Slack fala do relatório.", "pt"),
    ("Você tem cinco e-mails não lidos.", "pt"),
    ("Hoje faz vinte e oito graus em São Paulo.", "pt"),
    ("Criei a pasta projetos na área de trabalho.", "pt"),
    ("Pronto, o Wi-Fi voltou.", "pt"),
    ("Sure, the text editor is open.", "en"),
    ("You have two meetings tomorrow morning.", "en"),
    ("I sent the email to Ana.", "en"),
    ("I found the contract in your documents.", "en"),
    ("I will remind you at three.", "en"),
    ("The last Slack message is about the report.", "en"),
    ("You have five unread emails.", "en"),
    ("It is twenty degrees in London today.", "en"),
    ("I created the projects folder on the desktop.", "en"),
    ("Done, the Wi-Fi is back.", "en"),
)


def take_n[T](items: tuple[T, ...] | list[T], n: int) -> list[T]:
    """``n`` items, cycling when the list is shorter."""
    return list(islice(cycle(items), n)) if items else []


# --------------------------------------------------------------------------- voice models


def find_models(paths: Paths) -> Path | None:
    """The installed models, else the research download linked into a temporary folder."""
    if not models.missing_required(models.verify(paths.models_dir)):
        return paths.models_dir
    if RESEARCH_CACHE.is_dir():
        tmp = Path(tempfile.mkdtemp(prefix="jarvis-measure-models-"))
        models.link_from(RESEARCH_CACHE, tmp)
        if (tmp / models.PARAKEET_DIR).exists() and (tmp / "silero_vad.onnx").exists():
            return tmp
    return None


@dataclass
class Voice:
    """The voice module's own models, loaded once for the whole kit."""

    models_dir: Path
    transcribe: stt.Transcriber
    wake: wake.WakeModels
    prefix: np.ndarray | None

    @classmethod
    def load(cls, models_dir: Path) -> Voice:
        wake_files = [models_dir / models.WAKE_DIR / "hey_jarvis.onnx"]
        if models.pt_wake_ok(models_dir):
            wake_files.append(models_dir / models.PT_WAKE_MODEL)
        prefix = stt.load_prefix() if models.PREFIX_WAV.exists() else None
        return cls(models_dir, stt.Transcriber(models_dir / models.PARAKEET_DIR), wake.WakeModels(wake_files), prefix)

    def detector(self) -> vad.SpeechDetector:
        return vad.SpeechDetector(self.models_dir / "silero_vad.onnx")

    def local_voice(self) -> tts.LocalVoice | None:
        d = self.models_dir / models.PIPER_DIR
        return tts.LocalVoice(d) if any(d.glob("*.onnx")) else None


# --------------------------------------------------------------------------- audio


@dataclass
class Barge:
    raw: np.ndarray
    aec: np.ndarray | None
    cue: int  # sample where the user was told to talk
    said: str = BARGE_SAY  # what the user said over him (decides the expected outcome)
    play_start: float | None = None  # seconds from play() to the first audio handed to the device


class AudioIO(Protocol):
    has_aec: bool

    def phrases(self, kind: str, n: int) -> list[tuple[str, str]]:
        """(text, language) the user reads for ``kind``: call, request, command."""
        ...

    def take(self, kind: str, index: int, seconds: float) -> np.ndarray: ...

    def stream(self, seconds: float) -> Iterator[np.ndarray]:
        """Raw 32 ms blocks for ``seconds`` (the free-talk part)."""
        ...

    async def talk_over(
        self, text: str, language: str, *, cue_at: float, seconds: float, headset: bool, on_cue: Callable[[], None]
    ) -> Barge: ...

    def close(self) -> None: ...


class RealAudio:
    """The user's microphone (and the echo-cancelled source when loaded) and speaker."""

    def __init__(self, voices: dict[str, str]) -> None:
        self.voices = voices
        self._q: queue.Queue[tuple[np.ndarray, np.ndarray | None]] = queue.Queue()
        self.mic = mic.Microphone(lambda raw, aec: self._q.put((raw, aec)))
        self.has_aec = False
        self.source = ""

    @staticmethod
    def capture_ready() -> str | None:
        """None when a capture command exists, else what to install."""
        return None if shutil.which("parec") or shutil.which("pw-record") else "sudo apt install pulseaudio-utils"

    async def open(self) -> None:
        sources, default, _sink = await mic.list_sources()
        chosen = mic.choose_source(sources, default=default)
        if chosen is None:
            raise RuntimeError("no microphone found")
        self.has_aec = any(s.name == mic.AEC_SOURCE for s in sources)
        self.source = chosen.description or chosen.name
        self.mic.start(chosen.name, aec_source=mic.AEC_SOURCE if self.has_aec else None)

    def phrases(self, kind: str, n: int) -> list[tuple[str, str]]:
        table = {"call": CALLS, "request": REQUESTS, "command": tuple((t, lang) for t, lang, _ in COMMANDS)}
        return take_n(table[kind], n)

    def _drain(self) -> None:
        with contextlib.suppress(queue.Empty):
            while True:
                self._q.get_nowait()

    def _record(self, seconds: float) -> tuple[np.ndarray, np.ndarray | None]:
        raw: list[np.ndarray] = []
        aec: list[np.ndarray] = []
        end = time.monotonic() + seconds
        while (left := end - time.monotonic()) > 0:
            with contextlib.suppress(queue.Empty):
                r, a = self._q.get(timeout=min(left, 0.1))
                raw.append(r)
                if a is not None:
                    aec.append(a)
        joined = np.concatenate(raw) if raw else np.zeros(0, np.float32)
        return joined, (np.concatenate(aec) if aec else None)

    def take(self, kind: str, index: int, seconds: float) -> np.ndarray:
        self._drain()
        return self._record(seconds)[0]

    def stream(self, seconds: float) -> Iterator[np.ndarray]:
        self._drain()
        end = time.monotonic() + seconds
        while (left := end - time.monotonic()) > 0:
            with contextlib.suppress(queue.Empty):
                yield self._q.get(timeout=min(left, 0.1))[0]

    async def talk_over(
        self, text: str, language: str, *, cue_at: float, seconds: float, headset: bool, on_cue: Callable[[], None]
    ) -> Barge:
        clip = await tts.EdgeVoice(self.voices).synth(text, language, first_timeout=5.0)
        player = tts.Player()
        if self.has_aec:
            player.route_to(mic.AEC_SINK)
        self._drain()
        started = time.monotonic()
        playing = threading.Thread(target=player.play, args=(clip,), daemon=True)
        playing.start()
        timer = threading.Timer(cue_at, on_cue)
        timer.start()
        raw, aec = await asyncio.to_thread(self._record, seconds)
        timer.cancel()
        player.halt()
        await asyncio.to_thread(playing.join, 2.0)
        play_start = player.first_frame_at - started if player.first_frame_at else None
        return Barge(raw, aec, int(cue_at * mic.RATE), play_start=play_start)

    def close(self) -> None:
        self.mic.close()


class FileAudio:
    """Fixture recordings instead of the microphone (``--simulate``)."""

    has_aec = True
    CALLS = (
        ("hey_jarvis_ryan", "Hey Jarvis.", "en"),
        ("hey_jarvis_guy", "Hey Jarvis.", "en"),
        ("hey_jarvis_abaixa_volume", "Hey Jarvis. Abaixa o volume.", "pt"),
        ("long_pt", "Jarvis, abre o editor de texto e escreve uma lista de compras.", "pt"),
    )
    REQUESTS = (
        ("long_pt", "Jarvis, abre o editor de texto e escreve uma lista de compras.", "pt"),
        ("user_abre_terminal", "Abre o terminal, por favor.", "pt"),
        ("reply_pt", "Claro. Vou abrir o editor de texto agora e escrever a lista de compras para você.", "pt"),
        ("que_horas", "Que horas são?", "pt"),
    )
    COMMANDS = (
        ("abaixa_volume", "Abaixa o volume.", "pt"),
        ("para_tudo", "Para tudo.", "pt"),
        ("user_para_tudo", "Para tudo.", "pt"),
        ("que_horas", "Que horas são?", "pt"),
    )
    #: Ordinary talk without the name (false alarms).
    TALK = ("que_horas", "abaixa_volume", "reply_pt", "noise_only", "para_tudo", "user_abre_terminal")

    def __init__(self, folder: Path = FIXTURES) -> None:
        self.folder = folder

    @staticmethod
    def expected_command(text: str) -> str:
        return {"Abaixa o volume.": "volume_down", "Para tudo.": "stop", "Que horas são?": "time"}[text]

    def missing(self) -> list[str]:
        names = {n for table in (self.CALLS, self.REQUESTS, self.COMMANDS) for n, _, _ in table} | set(self.TALK)
        names |= {"barge_user_abre_terminal_raw", "barge_user_abre_terminal_aec"}
        return sorted(n for n in names if not (self.folder / f"{n}.wav").exists())

    def _table(self, kind: str) -> tuple[tuple[str, str, str], ...]:
        return {"call": self.CALLS, "request": self.REQUESTS, "command": self.COMMANDS}[kind]

    def phrases(self, kind: str, n: int) -> list[tuple[str, str]]:
        return [(text, lang) for _, text, lang in take_n(self._table(kind), n)]

    def take(self, kind: str, index: int, seconds: float) -> np.ndarray:
        name = take_n(self._table(kind), index + 1)[index][0]
        return mic.read_wav(self.folder / f"{name}.wav")

    def stream(self, seconds: float) -> Iterator[np.ndarray]:
        audio = np.concatenate([mic.read_wav(self.folder / f"{n}.wav") for n in self.TALK])
        yield from mic.blocks(audio)

    async def talk_over(
        self, text: str, language: str, *, cue_at: float, seconds: float, headset: bool, on_cue: Callable[[], None]
    ) -> Barge:
        on_cue()
        # make_fixtures: Jarvis's reply with the user saying this from 1.5 s, raw and echo-cancelled.
        said = "Abre o terminal, por favor."
        raw = mic.read_wav(self.folder / "barge_user_abre_terminal_raw.wav")
        aec = mic.read_wav(self.folder / "barge_user_abre_terminal_aec.wav")
        if headset:  # a headset: the mic hears the user and almost none of Jarvis
            return Barge(aec, None, int(1.5 * mic.RATE), said)
        return Barge(raw, aec, int(1.5 * mic.RATE), said)

    def close(self) -> None:
        return None


# --------------------------------------------------------------------------- Claude


def adapter_for(user: Paths, *, simulate: bool, log: Path) -> list[str] | None:
    from linux_jarvis.core import adapter

    if simulate:
        return [sys.executable, str(FAKE_ADAPTER), str(log)]
    return adapter.adapter_command(user)


@contextlib.asynccontextmanager
async def brain(command: list[str] | None, work: Paths) -> AsyncIterator[Any]:
    """core's own ACP brain, with no tools attached (only the answer's timing matters)."""
    from linux_jarvis.core import adapter
    from linux_jarvis.core.brain import AcpBrain
    from linux_jarvis.core.bridge import McpBridge
    from linux_jarvis.core.events import EventBus
    from linux_jarvis.tools.backends import Backends

    backends = Backends()
    b = AcpBrain(
        bus=EventBus(asyncio.get_running_loop()),
        bridge=McpBridge(lambda: backends.mcp),
        command=lambda: command,
        env=lambda: adapter.adapter_env(work),
        cwd=adapter.work_dir(work),
        log_dir=work.log_dir,
        missing_hint=str(adapter.install_dir(work)),
    )
    try:
        yield b
    finally:
        await b.stop()


# --------------------------------------------------------------------------- windows


@dataclass(frozen=True)
class Read:
    ok: bool
    seconds: float
    count: int = 0
    more: int = 0
    app: str = ""
    reason: str = ""


class ReadOnlyPolicy(StubPolicy):
    """Reads inside the kit's own request; nothing else. What the user blocked in apps.toml
    (an app or a site) stays blocked. The file is only read."""

    def __init__(self, apps_file: Path) -> None:
        super().__init__(allow={Category.READ})
        self.apps: dict[str, AppPermission] = {}
        self.sites: dict[str, AppPermission] = {}
        with contextlib.suppress(OSError, tomllib.TOMLDecodeError):
            from linux_jarvis.policy.apps import parse

            state, _problems = parse(tomllib.loads(apps_file.read_text(encoding="utf-8")))
            self.apps, self.sites = dict(state.apps), dict(state.sites)

    def blocked(self, action: Action) -> bool:
        from linux_jarvis.integrations.browser.api import lookup_site

        site = lookup_site(action.site, self.sites) if action.site else None
        return self.apps.get(action.app or "") is AppPermission.BLOCKED or (
            site is not None and site[1] is AppPermission.BLOCKED
        )

    async def authorize(self, action: Action, ctx: RequestContext) -> Verdict:
        if self.blocked(action):
            self.calls.append(action)
            return Verdict(
                False, Decision.REFUSED, "app:blocked", reason="blocked in apps.toml", category=action.category
            )
        return await super().authorize(action, ctx)


@dataclass
class Host:
    """The ``ToolHost`` the tools run under (``tools.runtime.install``)."""

    paths: Paths
    backends: Any
    bus: Any
    policy: PolicyEngine
    request: RequestContext | None = None

    def current_request(self) -> RequestContext | None:
        return self.request


@dataclass
class FakeDesktop:
    """``--simulate``: answers ``window`` and ``look`` like a page of ``count`` elements."""

    count: int = 240
    delay: float = 0.05
    app: str = "firefox"
    last: Any = None
    reads: int = field(default=0)

    async def window(self, ref: str | None) -> Any:
        from linux_jarvis.desktop.api import WindowInfo

        return WindowInfo(id="1", app=self.app, title=ref or "Inbox", focused=True)

    async def resolve_open(self, target: str, app: str | None) -> Any:
        raise NotImplementedError

    async def open(self, target: Any, *, cancel: Any) -> Any:
        raise NotImplementedError

    async def look(self, window: Any, *, find: str | None, image: bool, cancel: Any) -> Any:
        from linux_jarvis.desktop.api import Snapshot

        await asyncio.sleep(self.delay)
        self.reads += 1
        shown = min(self.count, 900)
        lines = [f"window: {window.app} | {window.title}"] + [f'[{i}] link "item {i}"' for i in range(1, shown + 1)]
        self.last = Snapshot(window, "\n".join(lines), count=shown, more=self.count - shown)
        return self.last

    async def plan_act(self, window: Any, steps: Any) -> Any:
        raise NotImplementedError

    async def act(self, window: Any, steps: Any, *, credentials: Any, cancel: Any) -> Any:
        raise NotImplementedError


class Desktop:
    """Reads one window through the ``look`` tool and keeps only numbers."""

    def __init__(self, impl: Any) -> None:
        self.impl = impl

    async def read(self, window: str = "") -> Read:
        from linux_jarvis import tools
        from linux_jarvis.tools import runtime

        self.impl.last = None
        req = RequestContext(origin=Origin.CLI)
        t0 = time.perf_counter()
        with runtime.using_request(req):
            res = await tools.call("look", {"window": window})
        seconds = time.perf_counter() - t0
        snap = self.impl.last
        if not res.ok or snap is None:
            return Read(False, seconds, reason=res.reason or "no list")
        return Read(True, seconds, snap.count, snap.more, snap.window.app)


@contextlib.asynccontextmanager
async def desktop(user: Paths, work: Paths, *, simulate: bool) -> AsyncIterator[Desktop]:
    """The ``look`` tool wired to the real desktop backend (or the fake one)."""
    from linux_jarvis.core.events import EventBus, GLibLoop
    from linux_jarvis.integrations.vault.filter import VaultSecretFilter
    from linux_jarvis.tools import runtime
    from linux_jarvis.tools.backends import Backends

    backends = Backends()
    backends.register("secrets", VaultSecretFilter())
    policy = ReadOnlyPolicy(user.apps_file)
    host = Host(work, backends, EventBus(asyncio.get_running_loop()), policy)
    glib: GLibLoop | None = None
    session: Any = None
    try:
        if simulate:
            impl: Any = FakeDesktop()
        else:
            glib, session, impl = await _real_desktop(user, work, backends)
        backends.register("desktop", impl)
        runtime.install(host)
        yield Desktop(impl)
    finally:
        runtime.install(None)
        if session is not None:
            session.close()
        if glib is not None:
            glib.stop()


async def _real_desktop(user: Paths, work: Paths, backends: Any) -> tuple[Any, Any, Any]:
    from linux_jarvis.core.events import GLibLoop
    from linux_jarvis.desktop import atspi
    from linux_jarvis.desktop.apps import AppStore
    from linux_jarvis.desktop.backend import DesktopImpl
    from linux_jarvis.desktop.bus import SessionBus
    from linux_jarvis.desktop.portal import RemoteDesktop, Screenshot
    from linux_jarvis.desktop.service import a11y_bus_reachable
    from linux_jarvis.desktop.windows import Windows
    from linux_jarvis.integrations.browser.backend import AtspiBrowser

    class KitApps(AppStore):
        """apps.toml read-only: an app the user has not answered counts as "on request"
        (the user put the window in front for the kit); blocked stays blocked."""

        def permission(self, app: str) -> AppPermission | None:
            return super().permission(app) or AppPermission.ON_REQUEST

    class Recording(DesktopImpl):
        last: Any = None

        async def look(self, window: Any, *, find: str | None, image: bool, cancel: Any) -> Any:
            self.last = await super().look(window, find=find, image=image, cancel=cancel)
            return self.last

    if not atspi.available():
        raise RuntimeError("Atspi is not installed (sudo apt install gir1.2-atspi-2.0)")
    session = SessionBus()
    if not await a11y_bus_reachable(session):
        session.close()
        raise RuntimeError("the accessibility bus does not answer")
    glib = GLibLoop().start()
    await glib.run(atspi.init, timeout=3.0)
    backends.register("browser", AtspiBrowser(glib))
    store = KitApps(user.apps_file)
    impl = Recording(
        glib=glib,
        backends=backends,
        windows=Windows(glib, session, store=store),
        store=store,
        outputs_dir=work.outputs_dir,
        portal=RemoteDesktop(session),
        screenshot=Screenshot(session),
    )
    return glib, session, impl


# --------------------------------------------------------------------------- memory


def memory_copy(user: Paths, work: Paths) -> tuple[Any, bool]:
    """(MemoryCore over a private copy of the user's memory, True when there was one)."""
    from linux_jarvis.memory.store import open_core

    had = False
    if user.memory_dir.is_dir():
        shutil.copytree(user.memory_dir, work.memory_dir, dirs_exist_ok=True)
        had = True
    if user.db_file.is_file():
        src = sqlite3.connect(f"file:{user.db_file}?mode=ro", uri=True)
        dst = sqlite3.connect(work.db_file)
        try:
            src.backup(dst)
        finally:
            src.close()
            dst.close()
        had = True
    return open_core(work), had


# --------------------------------------------------------------------------- weight


def daemon_pid(user: Paths) -> int | None:
    from linux_jarvis import protocol

    try:
        data = protocol.call("ping", path=user.socket, timeout=3.0)
    except Exception:
        return None
    return int(data["pid"]) if isinstance(data, dict) and data.get("pid") else None


def process_tree(pid: int) -> list[int]:
    out, todo = [], [pid]
    while todo:
        p = todo.pop()
        out.append(p)
        for task in Path(f"/proc/{p}/task").glob("*/children"):
            with contextlib.suppress(OSError):
                todo += [int(c) for c in task.read_text().split()]
    return out


def usage(pid: int) -> tuple[float, float]:
    """(resident memory in MB, processor seconds used so far) of one process."""
    rss = 0.0
    for line in Path(f"/proc/{pid}/status").read_text().splitlines():
        if line.startswith("VmRSS:"):
            rss = int(line.split()[1]) / 1024
    fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    ticks = int(fields[11]) + int(fields[12])  # utime, stime (fields 14 and 15 of stat)
    return rss, ticks / os.sysconf("SC_CLK_TCK")
