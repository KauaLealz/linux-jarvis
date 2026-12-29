"""Events the voice subsystem adds (core/events.py allows new types in the owner's module).

Requested for the shared contract in docs/dev/requests/voice.md; until then the
consumers (core, policy) can subscribe to these classes directly.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from linux_jarvis.core.events import Event


@dataclass(frozen=True, kw_only=True)
class WakeHeard(Event):
    """The name was heard: core may read the active window now (plan 1604-1606)."""

    score: float
    source: str = "wake"  # "wake", "talk" (Super+J / jarvis talk), "follow_up"


@dataclass(frozen=True, kw_only=True)
class VoicePaused(Event):
    """Someone talks over Jarvis: speech paused; the request's next step must wait (V5)."""

    turn_id: int | None = None


@dataclass(frozen=True, kw_only=True)
class VoiceResumed(Event):
    """The pause is over ("continua" or only a noise): the next step may run."""

    turn_id: int | None = None


@dataclass(frozen=True, kw_only=True)
class ModeRequested(Event):
    """A voice direct command asked for a mode ("modo cauteloso"). Tightening applies at
    once; a looser mode must open policy's confirmation (plan 2190-2191)."""

    mode: str  # "careful" | "balanced" | "auto"
    source: str = "voice"
    seconds: float | None = None  # "modo autônomo por uma hora" (plan 378)


@dataclass(frozen=True, kw_only=True)
class AppPermissionRequested(Event):
    """A voice direct command for one app or site ("Jarvis, bloqueia o WhatsApp", "nunca
    olhe este site", plan 245, 330, 385). Voice resolves ``name`` against apps.toml and
    calls policy: tightening applies at once, loosening waits for a click. A name that
    matches nothing goes to Claude as a normal request (``text``)."""

    name: str  # what was said, or commands.HERE_SITE / HERE_APP
    permission: str  # "allowed" | "on_request" | "blocked"
    text: str = field(repr=False)
    language: str = "en"


@dataclass(frozen=True, kw_only=True)
class Heard(Event):
    """A finished utterance (text only; audio never leaves the machine). For log -f.

    ``text`` is empty for route "ignored" (talk not meant for Jarvis is not kept) and never
    appears in the event's repr, so a debug log of the event carries no words (plan 2676).
    """

    text: str = field(repr=False)
    language: str
    seconds: float
    route: str  # "command:<id>", "request", "ignored", "barge:<outcome>"
