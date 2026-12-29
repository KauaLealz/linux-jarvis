"""One function per row of the K01 table (plan 2846-2864). Each one fills ``kit.rows``.

The analysis functions (``analyze_take``, ``false_alarms``, ``analyze_barge``,
``first_sentences``...) take the voice module's objects as arguments, so the tests run them
on fixture audio and fakes.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import numpy as np
from scripts.measure import budget, sources
from scripts.measure.budget import Row, blocked, judge, median, p90, skipped
from scripts.measure.prompt import Prompter

from linux_jarvis.audio import bargein, commands, stt, vad, wake
from linux_jarvis.audio.mic import BLOCK, RATE, RingBuffer, blocks
from linux_jarvis.config import Config
from linux_jarvis.paths import Paths


class Blocked(Exception):
    """A step cannot run here; the message says what is missing."""


@dataclass
class Counts:
    calls: int = 20
    talk_minutes: float = 10.0
    requests: int = 20
    commands: int = 10
    claude: int = 20
    tts: int = 20
    reads: int = 3
    weight_minutes: float = 60.0


@dataclass
class Kit:
    mode: str  # "real", "simulate" or "dry"
    prompter: Prompter
    user: Paths
    work: Paths
    config: Config
    counts: Counts = field(default_factory=Counts)
    models: tuple[str, ...] = ("sonnet", "haiku")
    audio: Any = None
    voice: sources.Voice | None = None
    play_start: float | None = None
    rows: dict[str, Row] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    @property
    def simulate(self) -> bool:
        return self.mode == "simulate"

    def put(self, row: Row) -> None:
        self.rows[row.key] = row

    def ensure_voice(self) -> sources.Voice:
        if self.voice is None:
            found = sources.find_models(self.user)
            if found is None:
                raise Blocked(
                    f"voice models missing in {self.user.models_dir} (run the installer, or set "
                    "JARVIS_RESEARCH_CACHE to the research download)"
                )
            self.voice = sources.Voice.load(found)
        return self.voice

    async def ensure_audio(self) -> Any:
        if self.audio is None:
            if self.simulate:
                audio = sources.FileAudio()
                if missing := audio.missing():
                    raise Blocked(
                        f"fixture audio missing ({', '.join(missing[:3])}...): "
                        "uv run python tests/audio/make_fixtures.py"
                    )
            else:
                if need := sources.RealAudio.capture_ready():
                    raise Blocked(f"no capture command (parec or pw-record); needs: {need}")
                voices = {"pt": str(self.config.get("voice.portuguese")), "en": str(self.config.get("voice.english"))}
                audio = sources.RealAudio(voices)
                await audio.open()
                self.prompter.info(f"   microphone: {audio.source}; echo-cancelled source: {audio.has_aec}")
            self.audio = audio
        return self.audio


# --------------------------------------------------------------------------- analysis


VOICE_FLOOR = 0.003  # RMS: quieter than this is never counted as the voice


@dataclass
class Take:
    heard: bool
    text: str = ""
    end_of_speech: float = 0.0  # from the last loud block of the voice to the END mark
    decode: float = 0.0  # seconds the transcription took
    after_end: float = 0.0  # what is left of it once the pause ended (it starts at 0.15 s)
    seconds: float = 0.0  # length of the cut utterance
    segment: np.ndarray = field(default_factory=lambda: np.zeros(0, np.float32))


def analyze_take(audio: np.ndarray, transcribe: stt.Transcribe, detector: Any) -> Take:
    """Run the voice loop's own end-of-speech logic (Silero + ``vad.Endpointer``) over a
    recording and time the transcription that starts at each EARLY mark (plan 2105).

    A phrase read with a pause in it ("Claro. Vou abrir...") ends more than once: the text
    is every part joined, and the timings are those of the last end (the one the answer
    waits for)."""
    detector.reset()
    end = vad.Endpointer()
    ring = RingBuffer(seconds=max(2.0, len(audio) / RATE + 2.0))
    padded = np.concatenate([audio.astype(np.float32), np.zeros(int(1.5 * RATE), np.float32)])
    levels = _rms_blocks(padded)
    # The voice really ended at the last block clearly over the room's noise floor.
    loud = levels > max(VOICE_FLOOR, 4 * float(np.percentile(levels, 20)))
    early_at: int | None = None
    take = Take(False)
    texts: list[str] = []
    for block in blocks(padded):
        ring.extend(block)
        for mark in end.update(bool(detector.feed(block)), ring.total):
            if mark.kind is vad.Kind.EARLY:
                early_at = ring.total
            elif mark.kind is vad.Kind.RESUME:
                early_at = None
            elif mark.kind is vad.Kind.END:
                start = mark.start
                cut = early_at if early_at is not None else mark.sample
                segment = ring.since(start)[: cut - start]
                t0 = time.perf_counter()
                texts.append(transcribe(segment))
                decode = time.perf_counter() - t0
                voiced = np.flatnonzero(loud[start // BLOCK : cut // BLOCK])
                voice_end = start + (int(voiced[-1]) + 1) * BLOCK if len(voiced) else mark.sample
                take = Take(
                    True,
                    " ".join(t for t in texts if t),
                    end_of_speech=(ring.total - voice_end) / RATE,
                    decode=decode,
                    after_end=max(0.0, decode - (ring.total - cut) / RATE),
                    seconds=len(segment) / RATE,
                    segment=segment,
                )
                early_at = None
    return take


def command_of(take: Take, transcribe: stt.Transcribe, prefix: np.ndarray | None) -> str | None:
    """The direct command heard, with the voice loop's Portuguese-prefix retry for short phrases."""
    m = commands.match(wake.strip_name(take.text))
    if m is None and prefix is not None and stt.is_short(take.segment):
        again = stt.with_prefix(transcribe, take.segment, prefix)
        m = commands.match(wake.strip_name(again)) if again else None
    return m.do.value if m is not None else None


def wake_score(audio: np.ndarray, model: Any) -> float:
    model.reset()
    return max((model.score(b) for b in blocks(audio)), default=0.0)


def call_answered(audio: np.ndarray, model: Any, transcribe: stt.Transcribe) -> tuple[bool, float]:
    """Answered like the voice loop: above 0.95 at once, 0.5-0.95 only with the name in the text."""
    score = wake_score(audio, model)
    v = wake.verdict(score)
    if v is wake.Verdict.ANSWER:
        return True, score
    if v is wake.Verdict.CONFIRM:
        return wake.has_name(transcribe(audio)), score
    return False, score


def false_alarms(stream: Iterable[np.ndarray], model: Any, transcribe: stt.Transcribe) -> tuple[int, float]:
    """(times the name was "heard" in talk without it, seconds of audio). A 0.5-0.95 score
    counts only when the last 2 s, transcribed, contain the name; 2 s between alarms."""
    model.reset()
    ring = RingBuffer(seconds=2.0)
    alarms, quiet_until = 0, 0
    for block in stream:
        ring.extend(block)
        score = model.score(block)
        if ring.total < quiet_until:
            continue
        v = wake.verdict(score)
        if v is wake.Verdict.ANSWER or (v is wake.Verdict.CONFIRM and wake.has_name(transcribe(ring.last(2.0)))):
            alarms += 1
            quiet_until = ring.total + 2 * RATE
    return alarms, ring.total / RATE


@dataclass
class BargeResult:
    latency: float | None  # voice start to pause; None: never paused
    self_pauses: int  # pauses before the user was asked to talk
    understood: bool
    listening: bool  # False: no echo-cancelled source and speakers, so the loop does not listen


def _rms_blocks(audio: np.ndarray) -> np.ndarray:
    return np.array([bargein.rms(b) for b in blocks(audio)])


def analyze_barge(b: sources.Barge, detector: Any, transcribe: stt.Transcribe, *, headset: bool) -> BargeResult:
    """The voice loop's barge-in gate (``bargein.BargeDetector``) over one recording."""
    source = b.aec if b.aec is not None else b.raw
    listening = b.aec is not None or headset
    cue_block = b.cue // BLOCK
    levels = _rms_blocks(source)
    # What calibration measures: the level Jarvis alone leaves on the source (calibrate.run).
    gate = bargein.Gate(echo_rms=bargein.rms(source[: b.cue]))
    # The user's voice starts at the first block over that gate's level after the cue.
    after = np.flatnonzero(levels[cue_block:] > gate.level)
    onset = (cue_block + int(after[0])) * BLOCK if len(after) else None
    det = bargein.BargeDetector(detector, gate)
    det.reset()
    self_pauses, latency = 0, None
    if listening:
        for i, block in enumerate(blocks(source)):
            if not det.feed(block):
                continue
            at = (i + 1) * BLOCK
            if at < b.cue:
                self_pauses += 1
                det.reset()
                continue
            if onset is not None and at >= onset - BLOCK:
                latency = max(0.0, (at - onset) / RATE)
                break
    understood = False
    if onset is not None:
        # shortcut: the take keeps playing after the pause, so the phrase is transcribed from
        # the echo-cancelled source (the voice loop pauses first and uses the raw mic). Evolve
        # by halting the player live on the trigger if the two disagree on a real run.
        cut = source[max(0, onset - int(0.3 * RATE)) : onset + int(2.0 * RATE)]
        heard, _ = bargein.decide(transcribe(cut), len(cut) / RATE)
        understood = heard is bargein.decide(b.said, len(cut) / RATE)[0]
    return BargeResult(latency, self_pauses, understood, listening)


async def first_sentences(
    brain: Any, model: str, prompts: Sequence[tuple[str, str]], system: str, *, on_each: Callable[[int, float], None]
) -> tuple[list[float], float | None, list[str]]:
    """Seconds from sending each prompt to its first whole sentence (core.stream's cut), in
    one conversation; the ACP round trip of a small call (quota status) on that link; and
    the stop reason of each prompt that brought no text."""
    from linux_jarvis.core.brain import Sink
    from linux_jarvis.core.context import ContextParts, render
    from linux_jarvis.core.stream import SpeechSplitter

    # shortcut: a one-shot session with no tools; the conversation also lists the 11 tools
    # (more input tokens). Evolve to the conversation session if 0.1 disagrees with K01.
    session = await brain.open_session(
        "look",
        system=system,
        model=model,
        jarvis_tools=None,
        user_servers=[],
        request=lambda: None,
        persist=False,
        title="jarvis measure",
    )
    times: list[float] = []
    silent: list[str] = []
    try:
        for i, (text, language) in enumerate(prompts):
            splitter = SpeechSplitter()
            first: list[float] = []
            t0 = time.perf_counter()

            def on_text(
                chunk: str, splitter: SpeechSplitter = splitter, first: list[float] = first, t0: float = t0
            ) -> None:
                if not first and any(p.text for p in splitter.feed(chunk)):
                    first.append(time.perf_counter() - t0)

            prompt = render(ContextParts(now=datetime.now().astimezone(), language=language), text)
            stop = await brain.prompt(session, prompt, Sink(on_text=on_text))
            if not first and splitter.flush():  # one sentence with nothing after it: spoken at the end
                first.append(time.perf_counter() - t0)
            if first:
                times.append(first[0])
                on_each(i, first[0])
            else:
                silent.append(str(stop))
    finally:
        await brain.close_session(session)
    rtt = await acp_round_trip(brain)
    return times, rtt, silent


async def acp_round_trip(brain: Any, n: int = 5) -> float | None:
    conn = await brain.ensure()
    out = []
    for _ in range(n):
        t0 = time.perf_counter()
        try:
            await asyncio.wait_for(conn.quota_status(), 5)
        except Exception:
            return None
        out.append(time.perf_counter() - t0)
    return median(out)


async def synth_times(
    synth: Callable[[str, str], Awaitable[Any]], sentences: Sequence[tuple[str, str]]
) -> tuple[list[float], list[str]]:
    """Seconds to the first audio of each sentence (``tts.Clip.first_audio``), and the
    error of each sentence that brought no audio."""
    out: list[float] = []
    failed: list[str] = []
    for text, language in sentences:
        try:
            out.append(float((await synth(text, language)).first_audio))
        except Exception as exc:  # counted, not fatal: a timeout is a result too
            failed.append(type(exc).__name__)
    return out, failed


# --------------------------------------------------------------------------- steps


async def step_wake(kit: Kit) -> None:
    voice = kit.ensure_voice()
    audio = await kit.ensure_audio()
    p = kit.prompter
    answered, scores = 0, []
    phrases = audio.phrases("call", kit.counts.calls)
    for i, (text, _lang) in enumerate(phrases):
        if not p.go(f"   Call {i + 1}/{len(phrases)}: press Enter, then say \u201c{text}\u201d."):
            break
        p.info("   now")
        take = await asyncio.to_thread(audio.take, "call", i, 3.0)
        ok, score = await asyncio.to_thread(call_answered, take, voice.wake, voice.transcribe)
        answered += ok
        scores.append(score)
        p.info(f"   {'answered' if ok else 'missed'} (score {score:.2f})")
    if scores:
        # Scale to the plan's 20 calls so a shorter run still reads against "19 of 20".
        kit.put(
            judge(
                "wake_calls",
                round(answered * 20 / len(scores), 1),
                detail=f"{answered} of {len(scores)} calls",
                samples=scores,
            )
        )
    else:
        kit.put(skipped("wake_calls"))
    minutes = kit.counts.talk_minutes
    if not p.go(
        f"   Now {minutes:g} min of ordinary talk without the name (a call, a video, reading aloud). "
        "Nothing is saved: only the count of false alarms."
    ):
        kit.put(skipped("wake_false"))
        return
    with p.live("   listening...") as live:
        live("")
        alarms, seconds = await asyncio.to_thread(
            false_alarms, audio.stream(minutes * 60), voice.wake, voice.transcribe
        )
    per_hour = alarms * 3600 / seconds if seconds else None
    kit.put(judge("wake_false", per_hour, detail=f"{alarms} in {seconds / 60:.1f} min"))


async def step_stt(kit: Kit) -> None:
    voice = kit.ensure_voice()
    audio = await kit.ensure_audio()
    p = kit.prompter
    detector = voice.detector()
    pairs: list[tuple[str, str]] = []
    ends: list[float] = []  # requests: what a request to Claude waits for
    cmd_ends: list[float] = []
    decodes: list[float] = []
    afters: list[float] = []
    phrases = audio.phrases("request", kit.counts.requests)
    for i, (text, _lang) in enumerate(phrases):
        if not p.go(f"   Request {i + 1}/{len(phrases)}: press Enter, then read: \u201c{text}\u201d"):
            break
        p.info("   now")
        rec = await asyncio.to_thread(audio.take, "request", i, 7.0)
        take = await asyncio.to_thread(analyze_take, rec, voice.transcribe, detector)
        if take.heard:
            pairs.append((text, take.text))
            ends.append(take.end_of_speech)
            afters.append(take.after_end)
            decodes.append(take.decode)
        p.info(f"   heard: {take.text or '(nothing)'}")
    wer = budget.corpus_word_error(pairs)
    kit.put(judge("stt_requests", wer, detail=f"{len(pairs)} phrases") if pairs else skipped("stt_requests"))
    right = total = 0
    expected = [c for _, _, c in sources.COMMANDS]
    cmd_phrases = audio.phrases("command", kit.counts.commands)
    for i, (text, _lang) in enumerate(cmd_phrases):
        if not p.go(f"   Command {i + 1}/{len(cmd_phrases)}: press Enter, then say: \u201c{text}\u201d"):
            break
        p.info("   now")
        rec = await asyncio.to_thread(audio.take, "command", i, 3.0)
        take = await asyncio.to_thread(analyze_take, rec, voice.transcribe, detector)
        want = audio.expected_command(text) if kit.simulate else expected[i % len(expected)]
        got = await asyncio.to_thread(command_of, take, voice.transcribe, voice.prefix) if take.heard else None
        total += 1
        right += got == want
        if take.heard:
            cmd_ends.append(take.end_of_speech)
            afters.append(take.after_end)
            decodes.append(take.decode)
        p.info(f"   heard: {take.text or '(nothing)'} -> {got or 'no command'}")
    kit.put(judge("stt_commands", right / total, detail=f"{right} of {total}") if total else skipped("stt_commands"))
    both = f"requests {budget.fmt(median(ends), 's')}, commands {budget.fmt(median(cmd_ends), 's')}"
    kit.put(
        judge("end_of_speech", median(ends or cmd_ends), detail=both, samples=ends or cmd_ends)
        if ends or cmd_ends
        else skipped("end_of_speech")
    )
    took = f"decoding took {budget.fmt(median(decodes), 's')} (max {budget.fmt(max(decodes, default=None), 's')}), "
    took += "started at the first 0.15 s of silence"
    kit.put(judge("transcription", median(afters), detail=took, samples=afters) if afters else skipped("transcription"))
    kit.put(judge("stt_after_end", max(afters), samples=afters) if afters else skipped("stt_after_end"))


async def step_echo(kit: Kit) -> None:
    voice = kit.ensure_voice()
    audio = await kit.ensure_audio()
    p = kit.prompter
    understood: list[bool] = []
    self_pauses = 0
    ran = False
    for key, headset, setup in (
        ("barge_speaker", False, "Unplug the headset: he speaks on the speakers."),
        ("barge_headset", True, "Put the headset on: he speaks in it."),
    ):
        if not p.go(
            f"   {setup} He reads a long sentence; when NOW appears, say \u201c{sources.BARGE_SAY}\u201d over him. "
            "Press Enter to start."
        ):
            kit.put(skipped(key))
            continue
        b = await audio.talk_over(
            sources.BARGE_REPLY,
            "pt",
            cue_at=2.0,
            seconds=6.0,
            headset=headset,
            on_cue=lambda: p.info(f"   NOW: say \u201c{sources.BARGE_SAY}\u201d"),
        )
        if b.play_start is not None:
            kit.play_start = b.play_start
        res = await asyncio.to_thread(analyze_barge, b, voice.detector(), voice.transcribe, headset=headset)
        ran = True
        self_pauses += res.self_pauses
        understood.append(res.understood)
        if not res.listening:
            kit.put(
                Row(
                    key,
                    None,
                    "fail",
                    "no echo-cancelled source: with speakers he does not listen while talking (jarvis doctor loads it)",
                )
            )
            continue
        detail = "never paused" if res.latency is None else ""
        kit.put(judge(key, res.latency, detail=detail) if res.latency is not None else Row(key, None, "fail", detail))
        p.info(f"   paused after {budget.fmt(res.latency, 's')}; what you said understood: {res.understood}")
    if ran:
        kit.put(judge("barge_self", self_pauses))
        kit.put(
            judge(
                "barge_understood", sum(understood) / len(understood), detail=f"{sum(understood)} of {len(understood)}"
            )
        )
    else:
        kit.put(skipped("barge_self"))
        kit.put(skipped("barge_understood"))


async def step_claude(kit: Kit) -> None:
    from linux_jarvis import prompts
    from linux_jarvis.core import adapter
    from linux_jarvis.core.models import alias_for

    log = kit.work.log_dir / "fake-adapter.jsonl"
    command = sources.adapter_for(kit.user, simulate=kit.simulate, log=log)
    if not command:
        raise Blocked("claude-agent-acp not found (run the installer or set JARVIS_ACP_ADAPTER)")
    cfg = kit.config.get("claude")
    system = prompts.load("base", user_name=adapter.user_name())
    p = kit.prompter
    prompts_n = sources.take_n(sources.CLAUDE_PROMPTS, kit.counts.claude)
    medians: dict[str, float] = {}
    rtts: list[float] = []
    async with sources.brain(command, kit.work) as brain:
        for model in kit.models:
            tier = {"sonnet": "default", "haiku": "quick", "opus": "deep"}.get(model)
            alias = alias_for(tier, cfg) if tier else model  # type: ignore[arg-type]
            key = f"claude_{model}"
            if not p.go(f"   {len(prompts_n)} requests to {alias}. Press Enter."):
                kit.put(skipped(key))
                continue
            times, rtt, silent = await first_sentences(
                brain,
                alias,
                prompts_n,
                system,
                on_each=lambda i, s: p.info(f"   {i + 1}/{len(prompts_n)}: first sentence in {s:.2f} s"),
            )
            if rtt is not None:
                rtts.append(rtt)
            if not times:
                kit.put(Row(key, None, "fail", f"no text came (stop reasons: {', '.join(silent) or 'none'})"))
                continue
            medians[model] = m = median(times)  # type: ignore[assignment]
            kit.put(
                judge(
                    key,
                    m,
                    detail=f"p90 {p90(times):.2f} s, first of the session {times[0]:.2f} s, n={len(times)}",
                    samples=times,
                )
            )
    if medians:
        # The budget line is the model that answers by default (config claude.default).
        model = "sonnet" if "sonnet" in medians else next(iter(medians))
        kit.put(judge("claude_first", medians[model], detail=model))
    else:
        kit.put(skipped("claude_first"))
    kit.put(
        judge("acp_send", median(rtts), detail="quota-status round trip")
        if rtts
        else blocked("acp_send", "not measured")
    )


async def step_tts(kit: Kit) -> None:
    from linux_jarvis.audio import tts

    sentences = sources.take_n(sources.TTS_SENTENCES, kit.counts.tts)
    synth: Callable[[str, str], Awaitable[Any]]
    if kit.simulate:
        local = kit.ensure_voice().local_voice()
        if local is None:
            raise Blocked("local Piper voice missing in the models folder")
        synth = lambda text, _language: local.synth(text)  # noqa: E731
        kit.notes.append("Simulate: the local Piper voice stands in for edge-tts (no network).")
    else:
        edge = tts.EdgeVoice(
            {"pt": str(kit.config.get("voice.portuguese")), "en": str(kit.config.get("voice.english"))}
        )
        synth = lambda text, language: edge.synth(text, language, first_timeout=5.0)  # noqa: E731

    if not kit.prompter.go(f"   {len(sentences)} sentences to the voice service (text only, nothing plays)."):
        kit.put(skipped("tts_first_audio"))
        kit.put(skipped("synth_play"))
        return
    times, failed = await synth_times(synth, sentences)
    lost = f", {len(failed)} without audio ({', '.join(sorted(set(failed)))})" if failed else ""
    if not times:
        kit.put(Row("tts_first_audio", None, "fail", "no audio came" + lost))
        return
    first = float(np.median(times))
    kit.put(judge("tts_first_audio", first, detail=f"p90 {p90(times):.2f} s, n={len(times)}{lost}", samples=times))
    play = kit.play_start if kit.play_start is not None else budget.PLAY_START
    origin = "measured in the echo step" if kit.play_start is not None else "plan's measured 0.17 s"
    kit.put(
        judge("synth_play", round(first + play, 3), detail=f"synthesis {first:.2f} s + play {play:.2f} s ({origin})")
    )


def memory_search_times(user: Paths, work: Paths, requests: Sequence[str]) -> tuple[list[float], bool]:
    """Seconds per ``MemoryCore.context`` call on a private copy of the user's memory. One
    thread opens, uses and closes the copy (SQLite connections stay on their thread)."""
    core, had = sources.memory_copy(user, work)
    try:
        times = []
        for text in requests:
            t0 = time.perf_counter()
            core.context(text)
            times.append(time.perf_counter() - t0)
        return times, had
    finally:
        core.close()


async def step_context(kit: Kit) -> None:
    requests = [text for text, _ in sources.REQUESTS]
    times, had = await asyncio.to_thread(memory_search_times, kit.user, kit.work, requests)
    detail = "copy of your memory" if had else "empty memory (none found)"
    kit.put(judge("context", median(times), detail=f"memory search, {detail}; window read at the name", samples=times))


WEB = (
    ("web_gmail_list", "Gmail with the inbox list"),
    ("web_gmail_message", "Gmail with one message open (do not send anything)"),
    ("web_calendar", "Google Calendar (Agenda)"),
    ("web_meet", "a Meet test call (meet.google.com, a call with only you)"),
)
APPS = (
    ("app_firefox", "Firefox (the Ubuntu Snap)"),
    ("app_vscode", "VS Code"),
    ("app_slack", "Slack"),
    ("app_flatpak", "any Flatpak app"),
)


async def _reads(kit: Kit, desk: sources.Desktop, what: str) -> list[sources.Read] | None:
    p = kit.prompter
    if not p.go(f"   Press Enter, then bring {what} to the front within 5 s."):
        return None
    p.countdown(5, "   reading the window in")
    return [await desk.read("") for _ in range(kit.counts.reads)]


async def step_web(kit: Kit) -> None:
    await _desktop_rows(kit, WEB, web=True)


async def step_apps(kit: Kit) -> None:
    await _desktop_rows(kit, APPS, web=False)


async def _desktop_rows(kit: Kit, items: Sequence[tuple[str, str]], *, web: bool) -> None:
    try:
        ctx = sources.desktop(kit.user, kit.work, simulate=kit.simulate)
        desk = await ctx.__aenter__()
    except RuntimeError as exc:
        raise Blocked(str(exc)) from exc
    try:
        for key, what in items:
            reads = await _reads(kit, desk, what)
            if reads is None:
                kit.put(skipped(key))
                continue
            good = [r for r in reads if r.ok]
            if not good:
                kit.put(Row(key, None, "fail", reads[0].reason[:120]))
                kit.prompter.info(f"   not read: {reads[0].reason}")
                continue
            secs = [r.seconds for r in good]
            last = good[-1]
            detail = f"{last.app}: {last.count} elements" + (
                f", {last.more} more past the 900 cap" if last.more else ""
            )
            row = (
                judge(key, median(secs), detail=detail, samples=secs)
                if web
                else judge(key, last.count, detail=f"{last.app}, read in {median(secs):.2f} s", samples=secs)
            )
            kit.put(row)
            kit.prompter.info(f"   {detail}, {median(secs):.2f} s")
    finally:
        await ctx.__aexit__(None, None, None)


async def step_weight(kit: Kit) -> None:
    import os

    p = kit.prompter
    if kit.simulate:
        pid = os.getpid()
        kit.notes.append("Simulate: the weight row samples the kit's own process, not jarvisd.")
    else:
        pid = sources.daemon_pid(kit.user)
        if pid is None:
            raise Blocked("jarvisd is not running: start it with `jarvis` (voice on, browser open), then run again")
    minutes = kit.counts.weight_minutes
    if not p.go(f"   Sampling process {pid} and its children every 5 s for {minutes:g} min. Keep working normally."):
        kit.put(skipped("ram"))
        kit.put(skipped("cpu_idle"))
        return
    rss_daemon: list[float] = []
    rss_tree: list[float] = []
    cpu: list[float] = []
    every = 5.0 if minutes >= 1 else max(0.2, minutes * 60 / 5)
    end = time.monotonic() + minutes * 60
    _, last_cpu = sources.usage(pid)
    last_t = time.monotonic()
    with p.live("   sampling") as live:
        while time.monotonic() < end:
            await asyncio.sleep(min(every, max(0.0, end - time.monotonic())) or every)
            try:
                rss, used = sources.usage(pid)
                tree = 0.0
                for child in sources.process_tree(pid):
                    with contextlib.suppress(OSError, IndexError):
                        tree += sources.usage(child)[0]
            except OSError as exc:
                raise Blocked(f"process {pid} ended during the run") from exc
            now = time.monotonic()
            cpu.append(100 * (used - last_cpu) / (now - last_t))
            last_cpu, last_t = used, now
            rss_daemon.append(rss)
            rss_tree.append(tree)
            live(f"{rss:.0f} MB, {cpu[-1]:.1f}% of a core")
    if not rss_daemon:
        kit.put(skipped("ram"))
        kit.put(skipped("cpu_idle"))
        return
    start, peak = rss_daemon[0], max(rss_daemon)
    kit.put(
        judge(
            "ram",
            peak,
            detail=f"jarvisd; start {start:.0f} MB, growth {peak - start:+.0f} MB; "
            f"with children {max(rss_tree):.0f} MB",
            samples=rss_daemon,
        )
    )
    kit.put(judge("cpu_idle", median(cpu), detail=f"p90 {p90(cpu):.1f}%", samples=cpu))


@dataclass(frozen=True)
class Step:
    name: str
    title: str
    explain: str
    keys: tuple[str, ...]
    run: Callable[[Kit], Awaitable[None]]


STEPS: tuple[Step, ...] = (
    Step(
        "wake",
        "1. The name \u201cJarvis\u201d in your voice",
        "You call the name {calls} times (\u201cJarvis\u201d, \u201cEi, Jarvis\u201d, \u201cHey Jarvis\u201d), "
        "with low music in the background if you can, then talk normally for {talk} min without the name.\n"
        "Uses the voice module's wake word and its transcription check. Saves scores and counts, no audio.",
        ("wake_calls", "wake_false"),
        step_wake,
    ),
    Step(
        "stt",
        "2. Transcription, Portuguese and English",
        "You read {requests} requests and {commands} short commands shown on screen. The kit cuts each one "
        "with the voice loop's end-of-speech logic and transcribes it with Parakeet.\n"
        "Gives: word error against the shown text, commands recognized, end of speech and transcription time.",
        ("stt_requests", "stt_commands", "end_of_speech", "transcription", "stt_after_end"),
        step_stt,
    ),
    Step(
        "echo",
        "3. Talking over him: speakers and headset",
        "He reads a long sentence on your speakers, then on your headset; you say \u201cPara\u201d over him "
        "when NOW shows.\nUses the barge-in gate of the voice loop. Gives the time to pause, pauses with "
        "nobody talking and whether what you said was understood.",
        ("barge_speaker", "barge_headset", "barge_self", "barge_understood"),
        step_echo,
    ),
    Step(
        "claude",
        "4. Claude's first sentence",
        "{claude} short requests to each model ({models}) with your Claude Code login, through the same ACP "
        "connection Jarvis uses. This uses {claude_total} requests of your plan.\n"
        "Gives the time from sending to the first whole sentence, and the ACP round trip.",
        ("claude_sonnet", "claude_haiku", "claude_first", "acp_send"),
        step_claude,
    ),
    Step(
        "tts",
        "5. Edge TTS on your internet",
        "{tts} short sentences go to Microsoft's voice service (text only). Nothing is played.\n"
        "Gives the time to the first audio of each sentence.",
        ("tts_first_audio", "synth_play"),
        step_tts,
    ),
    Step(
        "context",
        "6. Building the context",
        "Searches a private copy of your memory with 20 requests (your files are only read).",
        ("context",),
        step_context,
    ),
    Step(
        "web",
        "7. Gmail, Calendar and Meet in your browser",
        "Open them in your browser, logged in. For each one you bring the window to the front and the kit "
        "reads it {reads} times through the look tool, read only: no click, no typing, nothing sent.\n"
        "Only the time and the number of elements are kept, never the text.",
        tuple(k for k, _ in WEB),
        step_web,
    ),
    Step(
        "apps",
        "8. The apps you use",
        "Same read for Firefox (Snap), VS Code, Slack and one Flatpak app. Esc skips an app you do not have.",
        tuple(k for k, _ in APPS),
        step_apps,
    ),
    Step(
        "weight",
        "9. Weight with everything on",
        "Start Jarvis with the voice on and keep the browser open. The kit samples jarvisd's memory and "
        "processor every 5 s for {weight} min while you work.",
        ("ram", "cpu_idle"),
        step_weight,
    ),
)


def explain(step: Step, kit: Kit) -> str:
    c = kit.counts
    return step.explain.format(
        calls=c.calls,
        talk=f"{c.talk_minutes:g}",
        requests=c.requests,
        commands=c.commands,
        claude=c.claude,
        claude_total=c.claude * len(kit.models),
        models=", ".join(kit.models),
        tts=c.tts,
        reads=c.reads,
        weight=f"{c.weight_minutes:g}",
    )
