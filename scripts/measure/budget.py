"""Targets, fallbacks and the time budget of K01. Pure: no I/O.

Sources in the plan: the time budget (1597-1621), the K01 table (2827-2868), the quality
targets (1158-1220), the voice requirements V1-V9 (574-634) and the risks (2996-3052).
Where the plan names no number, the target here is marked ``assumed`` in the report.
"""

from __future__ import annotations

import statistics
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass, field
from typing import Any

from rapidfuzz.distance import Levenshtein

from linux_jarvis.audio import phonetic

BLOCK_SECONDS = 0.032  # audio.mic.BLOCK_SECONDS: one microphone block
PLAY_START = 0.17  # plan 1614: "tocar soma 0,17 s" (already measured); the echo step measures it again


@dataclass(frozen=True)
class Spec:
    label: str
    unit: str  # "s", "%", "MB", "count", "ratio"
    target: float | None
    better: str  # "low" or "high"
    fallback: str
    assumed: bool = False  # the plan gives no number; the kit's own choice
    slack: float = 0.0  # the end is seen once per 32 ms block, so it can only land on one


#: The time-budget lines (plan 1597-1621), in order; their sum is the 2 s goal.
BUDGET: dict[str, Spec] = {
    "end_of_speech": Spec(
        "Notice the end of speech",
        "s",
        0.40,
        "low",
        "A request longer than 1.5 s waits for a 0.8 s pause (plan 2099), and the speech detector "
        "adds a little: shorten the long pause, or count it in the total.",
        slack=BLOCK_SECONDS,
    ),
    "transcription": Spec(
        "Finish the transcription",
        "s",
        0.15,
        "low",
        "Smaller model, Meet captions as text, or transcribe only at the end (plan risks).",
    ),
    "context": Spec(
        "Build the context",
        "s",
        0.05,
        "low",
        "Read the window when the name is heard and keep the memory search to fewer items.",
    ),
    "acp_send": Spec("Send over ACP", "s", 0.03, "low", "Keep one adapter connection open; check the adapter version."),
    "claude_first": Spec(
        "Claude's first sentence",
        "s",
        1.00,
        "low",
        "Haiku day to day, a smaller context and the confirmation sound (plan risks).",
    ),
    "synth_play": Spec("Synthesize and play", "s", 0.35, "low", "Local voice for the short sentences (plan K01)."),
}
TOTAL = Spec("Total: end of speech to the first word", "s", 2.0, "low", "The short sound at 1.2 s says it understood.")

#: The other rows of the K01 table.
ROWS: dict[str, Spec] = {
    "wake_calls": Spec(
        "Name: calls answered", "count", 19, "high", "Detector with your own recordings (plan B, 10 calls)."
    ),
    "wake_false": Spec(
        "Name: false alarms per hour of talk",
        "count",
        0.0,
        "low",
        "Detector with your own recordings, another name to call, or the keyboard shortcut.",
    ),
    "stt_requests": Spec(
        "Transcription: word error, requests", "ratio", 0.10, "low", "Another model (plan K01).", assumed=True
    ),
    "stt_commands": Spec(
        "Transcription: short commands recognized",
        "ratio",
        0.9,
        "high",
        "More phrases in the command list (plan K01).",
        assumed=True,
    ),
    "stt_after_end": Spec(
        "Transcription: worst wait after the end of speech",
        "s",
        1.0,
        "low",
        "Smaller model, Meet captions as text, or transcribe only at the end (plan risks).",
    ),
    "barge_speaker": Spec(
        "Talk over him, speakers: time to pause", "s", 0.5, "low", "Headset, lower volume or the stop shortcut."
    ),
    "barge_headset": Spec(
        "Talk over him, headset: time to pause", "s", 0.5, "low", "The stop shortcut (Super+Shift+J)."
    ),
    "barge_self": Spec(
        "Talk over him: pauses with nobody talking", "count", 0.0, "low", "Headset, lower volume or the stop shortcut."
    ),
    "barge_understood": Spec(
        "Talk over him: what was said understood", "ratio", 1.0, "high", "The stop shortcut (Super+Shift+J)."
    ),
    "claude_sonnet": Spec(
        "Claude first sentence, sonnet (median)",
        "s",
        1.0,
        "low",
        "Haiku day to day, a smaller context and the confirmation sound.",
    ),
    "claude_haiku": Spec(
        "Claude first sentence, haiku (median)",
        "s",
        1.0,
        "low",
        "Smaller context and the confirmation sound at 1.2 s.",
    ),
    "tts_first_audio": Spec(
        "Edge TTS: first audio (median)",
        "s",
        BUDGET["synth_play"].target - PLAY_START,  # type: ignore[operator]
        "low",
        "Local voice for the short sentences.",
    ),
    "web_gmail_list": Spec(
        "Gmail inbox: one read", "s", 1.0, "low", "Read only the list area and use more direct links (plan risks)."
    ),
    "web_gmail_message": Spec(
        "Gmail message open: one read", "s", 1.0, "low", "Read only part of the page and use direct links."
    ),
    "web_calendar": Spec("Calendar: one read", "s", 1.0, "low", "Read only part of the page and use direct links."),
    "web_meet": Spec(
        "Meet test call: one read", "s", 1.0, "low", "The text comes from the sound; adjust only the captions read."
    ),
    "app_firefox": Spec("Firefox (Snap): elements read", "count", 1, "high", "Window image and click by position."),
    "app_vscode": Spec("VS Code: elements read", "count", 1, "high", "Window image and click by position."),
    "app_slack": Spec("Slack: elements read", "count", 1, "high", "Window image and click by position."),
    "app_flatpak": Spec("A Flatpak app: elements read", "count", 1, "high", "Window image and click by position."),
    "ram": Spec("Weight: memory with the voice ready (peak)", "MB", 1536, "low", "Free the voice model when idle."),
    "cpu_idle": Spec(
        "Weight: processor, median over the run", "%", 5.0, "low", "Free the voice model when idle; fewer looks."
    ),
}

STATUSES = ("pass", "fail", "measured", "skipped", "blocked", "not measured")


@dataclass
class Row:
    key: str
    value: float | None = None
    status: str = "not measured"
    detail: str = ""
    samples: list[float] = field(default_factory=list)

    @property
    def spec(self) -> Spec:
        return BUDGET.get(self.key) or ROWS.get(self.key) or TOTAL

    def to_dict(self) -> dict[str, Any]:
        s = self.spec
        return {
            **asdict(self),
            "label": s.label,
            "unit": s.unit,
            "target": s.target,
            "assumed_target": s.assumed,
            "fallback": s.fallback if self.status == "fail" else "",
        }


def judge(key: str, value: float | None, *, detail: str = "", samples: Iterable[float] = ()) -> Row:
    """A row with its pass/fail against the target. ``value`` None means not measured."""
    row = Row(key, value, detail=detail, samples=[round(float(x), 4) for x in samples])
    if value is None:
        return row
    spec = row.spec
    if spec.target is None:
        row.status = "measured"
    elif spec.better == "low":
        row.status = "pass" if value <= spec.target + spec.slack + 1e-9 else "fail"
    else:
        row.status = "pass" if value >= spec.target - 1e-9 else "fail"
    return row


def skipped(key: str, why: str = "skipped by you") -> Row:
    return Row(key, None, "skipped", why)


def blocked(key: str, why: str) -> Row:
    return Row(key, None, "blocked", why)


def median(values: Sequence[float]) -> float | None:
    return float(statistics.median(values)) if values else None


def p90(values: Sequence[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return float(ordered[min(len(ordered) - 1, round(0.9 * (len(ordered) - 1)))])


# --------------------------------------------------------------------------- words


def words(text: str) -> list[str]:
    return phonetic.plain(text).split()


def word_error(reference: str, heard: str) -> float:
    """Word error rate: word substitutions, deletions and insertions over the reference words."""
    ref = words(reference)
    if not ref:
        return 0.0 if not words(heard) else 1.0
    return Levenshtein.distance(ref, words(heard)) / len(ref)


def corpus_word_error(pairs: Iterable[tuple[str, str]]) -> float | None:
    """Word error over all phrases together (long phrases weigh more, as they should)."""
    errors = total = 0
    for reference, heard in pairs:
        ref = words(reference)
        errors += Levenshtein.distance(ref, words(heard))
        total += len(ref)
    return errors / total if total else None


# --------------------------------------------------------------------------- budget


def total_row(rows: dict[str, Row]) -> Row:
    """Sum of the budget lines; not measured while any line is missing."""
    parts = [rows.get(k) for k in BUDGET]
    if any(r is None or r.value is None for r in parts):
        missing = [k for k, r in zip(BUDGET, parts, strict=True) if r is None or r.value is None]
        return Row("total", None, "not measured", "missing: " + ", ".join(missing))
    value = sum(r.value for r in parts if r is not None and r.value is not None)
    return judge("total", round(value, 3))


def fmt(value: float | None, unit: str) -> str:
    if value is None:
        return "-"
    if unit == "s":
        return f"{value:.3f} s" if value < 0.1 else f"{value:.2f} s"
    if unit == "ratio":
        return f"{value * 100:.0f}%"
    if unit == "%":
        return f"{value:.1f}%"
    if unit == "MB":
        return f"{value:.0f} MB"
    return f"{value:g}"


def target_text(spec: Spec) -> str:
    if spec.target is None:
        return "-"
    sign = "<=" if spec.better == "low" else ">="
    extra = " (+1 block)" if spec.slack else " (assumed)" if spec.assumed else ""
    return f"{sign} {fmt(spec.target, spec.unit)}{extra}"


def budget_lines(rows: dict[str, Row]) -> list[str]:
    """One printed line per budget line: number, target, pass/fail and the fallback on a fail."""
    out = []
    for key in (*BUDGET, "total"):
        row = rows.get(key) or (total_row(rows) if key == "total" else Row(key))
        spec = row.spec
        line = f"{spec.label:<40} {fmt(row.value, spec.unit):>9}  target {target_text(spec):<10} {row.status.upper()}"
        if row.status == "fail":
            line += f"\n{'':<42}if it does not fit: {spec.fallback}"
        elif row.detail and row.status != "pass":
            line += f"  ({row.detail})"
        out.append(line)
    return out


def markdown(rows: dict[str, Row], *, mode: str, date: str, notes: Sequence[str] = ()) -> str:
    """The report: the budget table, the other rows, what to change before 0.1."""
    total = total_row(rows)

    def table(keys: Iterable[str], getter: Any) -> list[str]:
        lines = ["| Line | Measured | Target | Result | If it does not fit |", "|---|---|---|---|---|"]
        for key in keys:
            row = getter(key)
            spec = row.spec
            result = row.status + (f": {row.detail}" if row.detail else "")
            lines.append(
                f"| {spec.label} | {fmt(row.value, spec.unit)} | {target_text(spec)} | {result} | "
                f"{spec.fallback if row.status == 'fail' else ''} |"
            )
        return lines

    out = [f"# K01 measurement, {date}", "", f"Mode: **{mode}**.", "", "## Time budget (plan 1597-1621)", ""]
    out += table((*BUDGET, "total"), lambda k: total if k == "total" else rows.get(k, Row(k)))
    out += ["", "## The rest of the K01 table (plan 2827-2868)", ""]
    out += table(ROWS, lambda k: rows.get(k, Row(k)))
    failed = [r for r in (*rows.values(), total) if r.status == "fail"]
    out += ["", "## Change before 0.1", ""]
    out += [f"- {r.spec.label}: {r.spec.fallback}" for r in failed] or ["- Nothing: every measured line fits."]
    if notes:
        out += ["", "## Notes", "", *[f"- {n}" for n in notes]]
    return "\n".join(out) + "\n"
