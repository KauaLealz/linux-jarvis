"""The K01 kit's pure part: targets, word error, the time-budget lines and the report."""

from __future__ import annotations

import pytest
from scripts.measure import budget
from scripts.measure.budget import Row, judge


def test_word_error_ignores_case_accents_and_punctuation() -> None:
    assert budget.word_error("Que horas são?", "que horas sao") == 0.0
    assert budget.word_error("abre o editor de texto", "abre o editor de testo") == pytest.approx(1 / 5)
    assert budget.word_error("para", "") == 1.0
    assert budget.word_error("", "") == 0.0


def test_corpus_word_error_weighs_long_phrases_more() -> None:
    pairs = [("um dois tres quatro", "um dois tres quatro"), ("cinco", "seis")]
    assert budget.corpus_word_error(pairs) == pytest.approx(1 / 5)
    assert budget.corpus_word_error([]) is None


def test_judge_against_low_and_high_targets() -> None:
    assert judge("claude_first", 0.99).status == "pass"
    assert judge("claude_first", 1.01).status == "fail"
    assert judge("wake_calls", 19).status == "pass"
    assert judge("wake_calls", 18).status == "fail"
    assert judge("ram", None).status == "not measured"


def test_end_of_speech_allows_one_microphone_block() -> None:
    assert judge("end_of_speech", 0.43).status == "pass"
    assert judge("end_of_speech", 0.44).status == "fail"


def test_total_needs_every_budget_line() -> None:
    rows = {k: judge(k, 0.1) for k in budget.BUDGET}
    assert budget.total_row(rows).value == pytest.approx(0.6)
    assert budget.total_row(rows).status == "pass"
    del rows["context"]
    total = budget.total_row(rows)
    assert total.value is None and "context" in total.detail


def test_one_printed_line_per_budget_line_with_the_fallback_on_a_fail() -> None:
    rows = {k: judge(k, 0.01) for k in budget.BUDGET}
    rows["claude_first"] = judge("claude_first", 1.4)
    lines = budget.budget_lines(rows)
    assert len(lines) == len(budget.BUDGET) + 1  # plus the total
    claude = next(line for line in lines if line.startswith("Claude's first sentence"))
    assert "FAIL" in claude and budget.BUDGET["claude_first"].fallback in claude
    assert "1.40 s" in claude
    assert all("FAIL" not in line for line in lines if not line.startswith("Claude"))


def test_report_lists_what_to_change_before_0_1() -> None:
    rows = {"tts_first_audio": judge("tts_first_audio", 0.9), "ram": Row("ram", None, "skipped", "skipped by you")}
    md = budget.markdown(rows, mode="real", date="2026-12-28", notes=["a note"])
    assert "## Time budget (plan 1597-1621)" in md
    assert f"- {budget.ROWS['tts_first_audio'].label}: {budget.ROWS['tts_first_audio'].fallback}" in md
    assert "| skipped: skipped by you |" in md
    assert "- a note" in md


def test_a_row_keeps_the_fallback_only_when_it_failed() -> None:
    assert judge("web_gmail_list", 1.5).to_dict()["fallback"].startswith("Read only the list area")
    assert judge("web_gmail_list", 0.5).to_dict()["fallback"] == ""
