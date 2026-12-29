"""The three instructions for Claude, verbatim from the plan (lines 3053-3210):
base.md (conversation), watch.md (proactive look), review.md (memory review).
Changing one requires running the 30 proof tasks again. Owner: core (K03).
"""

from __future__ import annotations

from importlib import resources

from linux_jarvis import brand

NAMES = ("base", "watch", "review")
#: How the product is named inside the verbatim prompt files; replaced by brand.NAME.
_NAME_IN_FILES = "Jarvis"


def load(name: str, *, user_name: str = "") -> str:
    """Prompt text with the product name from brand.py and ``{name}`` = the user's name."""
    if name not in NAMES:
        raise KeyError(name)
    text = (resources.files(__package__) / f"{name}.md").read_text(encoding="utf-8")
    return text.replace(_NAME_IN_FILES, brand.NAME).replace("{name}", user_name or "the user")
