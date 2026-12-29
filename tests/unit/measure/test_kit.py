"""The K01 kit: analysis on synthetic audio, the steps on their stand-ins, the command line.

Nothing here opens a microphone, a speaker, the desktop or Claude: the Claude step runs
over the fake ACP adapter, the window reads over the fake desktop behind the real ``look``
tool, the voice analysis over fake detectors.
"""

from __future__ import annotations

import io
import json
import time
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from scripts.measure import kit as kitmod
from scripts.measure import sources, steps
from scripts.measure.budget import Row
from scripts.measure.prompt import ENTER, ESC, QUIT, Prompter
from scripts.measure.steps import Counts, Kit

from linux_jarvis.audio.mic import BLOCK, RATE
from linux_jarvis.config import Config
from linux_jarvis.paths import Paths


class LevelDetector:
    """Speech while the block is loud (Silero stand-in, no hangover)."""

    def __init__(self, level: float = 0.01) -> None:
        self.level = level

    def feed(self, block: np.ndarray) -> bool:
        return float(np.sqrt(np.mean(block**2))) > self.level

    def reset(self) -> None:
        return None


def tone(seconds: float, amp: float = 0.1) -> np.ndarray:
    t = np.arange(int(seconds * RATE)) / RATE
    return (np.sin(2 * np.pi * 220 * t) * amp).astype(np.float32)


def quiet(seconds: float) -> np.ndarray:
    return (np.random.default_rng(0).standard_normal(int(seconds * RATE)) * 0.0005).astype(np.float32)


def make_kit(jpaths: Paths, tmp_path: Path, **counts: Any) -> Kit:
    return Kit(
        mode="simulate",
        prompter=Prompter(interactive=False, out=io.StringIO()),
        user=jpaths,
        work=sources.work_paths(tmp_path / "work"),
        config=Config.load(jpaths.config_file),
        counts=Counts(**counts),
        models=("haiku",),
    )


# --------------------------------------------------------------------------- analysis


def test_a_take_is_cut_by_the_voice_loop_and_timed_from_the_early_mark() -> None:
    audio = np.concatenate([quiet(0.5), tone(1.0), quiet(0.3), tone(1.0), quiet(0.5)])
    calls: list[int] = []

    def transcribe(segment: np.ndarray) -> str:
        calls.append(len(segment))
        time.sleep(0.3)
        return "abre o terminal" if len(calls) == 1 else "por favor"

    take = steps.analyze_take(audio, transcribe, LevelDetector())
    assert take.heard and take.text == "abre o terminal por favor"  # two ends, joined
    # The fake detector has no hangover, so the end comes 0.4 s minus the 0.15 s estimate.
    assert 0.2 <= take.end_of_speech <= 0.35
    assert take.decode >= 0.3
    assert take.after_end == pytest.approx(take.decode - 0.25, abs=0.04)


def test_nothing_heard_in_a_silent_take() -> None:
    assert not steps.analyze_take(quiet(2.0), lambda _a: "x", LevelDetector()).heard


class ScriptedWake:
    def __init__(self, scores: list[float]) -> None:
        self.scores = iter(scores)

    def score(self, block: np.ndarray) -> float:
        return next(self.scores, 0.0)

    def reset(self) -> None:
        return None


def test_a_call_is_answered_like_the_voice_loop() -> None:
    audio = tone(0.5)
    assert steps.call_answered(audio, ScriptedWake([0.2, 0.97]), lambda _a: "")[0]
    assert steps.call_answered(audio, ScriptedWake([0.7]), lambda _a: "Jarvis, abre")[0]
    assert not steps.call_answered(audio, ScriptedWake([0.7]), lambda _a: "que horas")[0]
    assert not steps.call_answered(audio, ScriptedWake([0.3]), lambda _a: "Jarvis")[0]


def test_false_alarms_count_once_per_two_seconds() -> None:
    blocks = [np.zeros(BLOCK, np.float32)] * int(10 * RATE / BLOCK)
    scores = [0.0] * len(blocks)
    scores[10] = scores[12] = 0.99  # the same alarm, 64 ms apart
    scores[200] = 0.6  # a maybe, not confirmed by the text
    alarms, seconds = steps.false_alarms(iter(blocks), ScriptedWake(scores), lambda _a: "bom dia")
    assert alarms == 1 and seconds == pytest.approx(len(blocks) * BLOCK / RATE)


def test_barge_in_latency_and_what_was_said() -> None:
    echo = (np.random.default_rng(1).standard_normal(int(3 * RATE)) * 0.002).astype(np.float32)
    aec = echo.copy()
    start = int(1.7 * RATE)
    aec[start : start + int(0.6 * RATE)] += tone(0.6, 0.05)
    b = sources.Barge(raw=aec, aec=aec, cue=int(1.5 * RATE), said="Para")
    res = steps.analyze_barge(b, LevelDetector(0.01), lambda _a: "Para.", headset=False)
    assert res.listening and res.self_pauses == 0
    assert res.latency is not None and res.latency <= 0.1
    assert res.understood
    wrong = steps.analyze_barge(b, LevelDetector(0.01), lambda _a: "abre o terminal agora mesmo", headset=False)
    assert not wrong.understood  # "para" expected a cancel, this would be the next request


def test_without_echo_cancelling_the_speakers_case_does_not_listen() -> None:
    raw = tone(3.0, 0.05)
    res = steps.analyze_barge(sources.Barge(raw, None, int(1.5 * RATE)), LevelDetector(), lambda _a: "", headset=False)
    assert not res.listening and res.latency is None


# --------------------------------------------------------------------------- steps


async def test_claude_step_over_the_fake_acp_adapter(jpaths: Paths, tmp_path: Path) -> None:
    kit = make_kit(jpaths, tmp_path, claude=2)
    await steps.step_claude(kit)
    row = kit.rows["claude_haiku"]
    assert row.status == "pass" and len(row.samples) == 2, row
    assert kit.rows["claude_first"].value == row.value
    assert kit.rows["acp_send"].value is not None
    sent = [json.loads(x) for x in (kit.work.log_dir / "fake-adapter.jsonl").read_text().splitlines()]
    prompts = [r for r in sent if r["kind"] == "prompt"]
    assert len(prompts) == 2 and "---" in json.dumps(prompts[0])  # the real context block


async def test_window_reads_go_through_the_look_tool_and_keep_only_numbers(jpaths: Paths, tmp_path: Path) -> None:
    kit = make_kit(jpaths, tmp_path, reads=2)
    await steps.step_web(kit)
    row = kit.rows["web_gmail_list"]
    assert row.status == "pass" and row.detail == "firefox: 240 elements" and len(row.samples) == 2
    saved = json.dumps({k: r.to_dict() for k, r in kit.rows.items()})
    assert "item 1" not in saved  # the window text never reaches the results


async def test_an_app_blocked_in_apps_toml_is_not_read(jpaths: Paths, tmp_path: Path) -> None:
    jpaths.apps_file.parent.mkdir(parents=True, exist_ok=True)
    jpaths.apps_file.write_text('[apps]\nfirefox = "blocked"\n')
    kit = make_kit(jpaths, tmp_path, reads=1)
    await steps.step_apps(kit)
    row = kit.rows["app_firefox"]
    assert row.status == "fail" and "blocked in apps.toml" in row.detail
    assert jpaths.apps_file.read_text() == '[apps]\nfirefox = "blocked"\n'  # only read


async def test_weight_samples_memory_and_processor(jpaths: Paths, tmp_path: Path) -> None:
    kit = make_kit(jpaths, tmp_path, weight_minutes=0.01)
    await steps.step_weight(kit)
    assert kit.rows["ram"].value and kit.rows["ram"].value > 10
    assert kit.rows["cpu_idle"].value is not None


def test_memory_is_searched_on_a_copy(jpaths: Paths, tmp_path: Path) -> None:
    from linux_jarvis.memory.store import open_core

    open_core(jpaths).close()  # the user's memory exists
    before = jpaths.db_file.stat().st_mtime_ns
    times, had = steps.memory_search_times(jpaths, sources.work_paths(tmp_path / "w"), ["abre o gmail"] * 3)
    assert had and len(times) == 3
    assert jpaths.db_file.stat().st_mtime_ns == before


# --------------------------------------------------------------------------- command line


def test_dry_run_explains_every_step_and_writes_nothing(jpaths: Paths, capsys: pytest.CaptureFixture[str]) -> None:
    assert kitmod.main(["--dry-run"]) == 0
    out = capsys.readouterr().out
    for step in steps.STEPS:
        assert step.title in out
    assert "Claude's first sentence" in out and "ready:" in out
    assert not jpaths.state_dir.exists() or not list(jpaths.state_dir.glob("measure-*"))


def test_counts_from_the_command_line() -> None:
    args = kitmod.parse_args(["--count", "3", "--weight-minutes", "1.5"])
    c = kitmod.counts_from(args)
    assert (c.calls, c.requests, c.commands, c.claude, c.tts, c.weight_minutes) == (3, 3, 3, 3, 3, 1.5)
    assert kitmod.counts_from(kitmod.parse_args(["--simulate"])).claude == kitmod.SIMULATE_COUNTS.claude


async def test_esc_skips_a_step_and_q_stops_but_keeps_what_was_measured(jpaths: Paths, tmp_path: Path) -> None:
    keys = iter([ESC, ENTER, ENTER, QUIT])
    kit = make_kit(jpaths, tmp_path)
    kit.prompter = Prompter(interactive=True, out=io.StringIO(), key=lambda: next(keys))

    async def measured(k: Kit) -> None:
        k.put(steps.judge("context", 0.01))

    async def asks(k: Kit) -> None:
        k.prompter.go("one more item")

    chosen = [
        steps.Step("a", "A", "", ("ram",), measured),
        steps.Step("b", "B", "", ("context",), measured),
        steps.Step("c", "C", "", ("cpu_idle",), asks),
    ]
    await kitmod.run(kit, chosen, tmp_path / "out.json")
    assert kit.rows["ram"].status == "skipped"
    assert kit.rows["context"].status == "pass"
    md = kitmod.save(kit, tmp_path / "m.json", "2026-12-28")
    data = json.loads((tmp_path / "m.json").read_text())
    assert data["rows"]["context"]["status"] == "pass" and md.exists()


def test_a_second_run_the_same_day_keeps_the_other_rows(jpaths: Paths, tmp_path: Path) -> None:
    out = tmp_path / "measure.json"
    kit = make_kit(jpaths, tmp_path)
    kit.rows = {"ram": steps.judge("ram", 900)}
    kitmod.save(kit, out, "2026-12-28")
    kit.rows = {"context": steps.judge("context", 0.01)}
    kitmod.save(kit, out, "2026-12-28")
    rows = json.loads(out.read_text())["rows"]
    assert rows["ram"]["value"] == 900 and rows["context"]["status"] == "pass"
    assert isinstance(kitmod.load_rows(out)["ram"], Row)


@pytest.mark.audio
async def test_voice_steps_on_the_fixture_recordings(jpaths: Paths, tmp_path: Path) -> None:
    """The voice module's real models on make_fixtures' recordings (never a microphone)."""
    if sources.FileAudio().missing() or sources.find_models(jpaths) is None:
        pytest.skip("needs tests/audio/make_fixtures.py recordings and the research models")
    kit = make_kit(jpaths, tmp_path, requests=4, commands=4)
    await steps.step_stt(kit)
    await steps.step_echo(kit)
    assert kit.rows["stt_commands"].value == 1.0
    assert (kit.rows["stt_requests"].value or 1) < 0.2
    assert kit.rows["end_of_speech"].value and 0.3 < kit.rows["end_of_speech"].value < 1.0
    assert kit.rows["barge_speaker"].status == "pass" and kit.rows["barge_understood"].value == 1.0
