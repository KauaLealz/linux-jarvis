from __future__ import annotations

import pytest

from linux_jarvis import brand, prompts


@pytest.mark.parametrize("name", prompts.NAMES)
def test_prompts_load_with_brand_and_user_name(name: str) -> None:
    text = prompts.load(name, user_name="João")
    assert brand.NAME in text and "{name}" not in text and "\f" not in text and "/ 80" not in text


def test_base_prompt_sections_in_order() -> None:
    text = prompts.load("base")
    heads = [line for line in text.splitlines() if line.startswith("# ")]
    assert heads == [
        "# Who you are",
        "# How you talk",
        "# How you work",
        "# Code",
        "# Listening",
        "# Offers",
        "# Learning",
        "# Safety",
        "# User rules",
    ]
    assert text.rstrip().endswith("never less careful than the Safety section.")


def test_watch_and_review_end_with_quiet() -> None:
    assert "<quiet/>" in prompts.load("watch") and prompts.load("review").rstrip().endswith("reply <quiet/>.")
