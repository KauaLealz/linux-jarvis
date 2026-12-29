"""The decision table: what happens to one action, as a pure function of the facts.

No IO here. ``decide(facts)`` walks a fixed list of checks; each check reads one table
and proposes an ``Effect``. The strictest effect wins (``max``), so a check can only
tighten what the others allow: that is how "a rule only tightens" holds by
construction. Tables (plan 337-378 for modes, 309-332 for apps, 1837-1870 for
categories, 1894-1917 for the loopholes):

* ``MODE_TABLE``: mode x category (the product table, row by row);
* ``APP_TABLE``: app permission x proactive (allowed / on_request / blocked / new);
* ``PROACTIVE_TABLE``: what the proactive look may do in each mode (read, never act).

The origin (voice, cli, offer, schedule) only decides where a question is shown, never
the answer: every origin goes through the same table. Owner: policy (K04).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from enum import IntEnum, StrEnum

from linux_jarvis.policy.types import AppPermission, Category, Mode


class Effect(IntEnum):
    """From the loosest to the strictest. The strictest effect of all checks wins."""

    DO = 0  # go ahead
    COUNTDOWN = 1  # auto mode: announce, run after 10 s unless cancelled
    ASK = 2  # a yes from the user, where the request was born
    REFUSE = 3  # no, with a one-line reason
    USER_ONLY = 4  # only the user may do this (pay, sudo, master password, codes...)


class AppState(StrEnum):
    """The permission an action's app or site has right now."""

    NONE = "none"  # the action has no app or site (run in the box, recall, ...)
    ALLOWED = AppPermission.ALLOWED.value
    ON_REQUEST = AppPermission.ON_REQUEST.value
    BLOCKED = AppPermission.BLOCKED.value
    NEW = "new"  # not in apps.toml yet: nothing is read before the answer (plan 1946)


#: Strictness of an app state, used to combine app and site (the stricter wins).
APP_RANK: dict[AppState, int] = {
    AppState.NONE: 0,
    AppState.ALLOWED: 0,
    AppState.ON_REQUEST: 1,
    AppState.NEW: 2,
    AppState.BLOCKED: 3,
}

# "Login in auto mode: does it on the sites you already approved" (plan 368-370).
APPROVED_SITE = "approved_site"

_C, _B, _A = Mode.CAREFUL, Mode.BALANCED, Mode.AUTO

#: The product table (plan 337-378): mode x category -> effect.
MODE_TABLE: dict[Category, dict[Mode, Effect | str]] = {
    # read ordinary files, search, open apps, change the volume: does it
    Category.READ: {_C: Effect.DO, _B: Effect.DO, _A: Effect.DO},
    Category.OPEN: {_C: Effect.DO, _B: Effect.DO, _A: Effect.DO},
    # click, fill, create and move files
    Category.EDIT: {_C: Effect.ASK, _B: Effect.DO, _A: Effect.DO},
    # send, publish, install, trash, change settings, Plane or Outline
    Category.SEND_CHANGE: {_C: Effect.ASK, _B: Effect.ASK, _A: Effect.COUNTDOWN},
    # fill a login from the vault
    Category.LOGIN: {_C: Effect.ASK, _B: Effect.ASK, _A: APPROVED_SITE},
    # listen to a call, an unknown command, a new MCP action
    Category.SENSITIVE: {_C: Effect.ASK, _B: Effect.ASK, _A: Effect.ASK},
    # pay, sudo, master password or a code, delete for good, give someone access
    Category.USER_ONLY: {_C: Effect.USER_ONLY, _B: Effect.USER_ONLY, _A: Effect.USER_ONLY},
}

#: App permission x proactive -> effect (plan 309-320). NEW inside a request depends on
#: the mode and is resolved by ``_new_app``.
APP_TABLE: dict[tuple[AppState, bool], Effect | None] = {
    (AppState.NONE, False): Effect.DO,
    (AppState.NONE, True): Effect.DO,
    (AppState.ALLOWED, False): Effect.DO,
    (AppState.ALLOWED, True): Effect.DO,  # "look on its own and use"
    (AppState.ON_REQUEST, False): Effect.DO,  # inside your request
    (AppState.ON_REQUEST, True): Effect.REFUSE,  # never on its own
    (AppState.BLOCKED, False): Effect.REFUSE,
    (AppState.BLOCKED, True): Effect.REFUSE,
    (AppState.NEW, False): None,  # see _new_app
    (AppState.NEW, True): Effect.REFUSE,  # nothing is read before the answer
}

#: The proactive look (plan 343-345, 1123): careful does not look; it never acts.
PROACTIVE_TABLE: dict[Mode, Effect] = {_C: Effect.REFUSE, _B: Effect.DO, _A: Effect.DO}


@dataclass(frozen=True)
class Facts:
    """Everything the table needs about one action, gathered by the engine."""

    mode: Mode
    category: Category
    app: AppState = AppState.NONE  # the stricter of the app's and the site's permission
    proactive: bool = False
    external_text: bool = False
    rule: Effect | None = None  # strictest effect of the matching rules
    rule_name: str = ""
    locked: bool = False  # the screen is locked
    sound_command: bool = False  # a sound command (still allowed when locked)
    question_open: bool = False  # a question is on screen
    hands: bool = False  # act: clicks and keys
    private: bool = False  # a private browser window
    login_site_approved: bool = False
    new_app_suggestion: AppState = AppState.ON_REQUEST  # "when in doubt, only when I ask"


@dataclass(frozen=True)
class Plan:
    """What the table decided. ``asks`` lists the checks that want a yes."""

    effect: Effect
    by: str  # decided_by: "mode:balanced", "app:blocked", "rule:<name>", ...
    reason: str = ""  # i18n key of the one-line reason (refusals)
    asks: frozenset[str] = field(default_factory=frozenset)
    inform_new_app: bool = False  # auto mode used its own suggestion: tell the user


Proposal = tuple[Effect, str, str] | None  # (effect, decided_by, reason key)


def _private(f: Facts) -> Proposal:
    return (Effect.REFUSE, "private", "policy.reason.private") if f.private else None


def _locked(f: Facts) -> Proposal:
    if f.locked and not f.sound_command:
        return Effect.REFUSE, "locked", "policy.reason.locked"
    return None


def _question_open(f: Facts) -> Proposal:
    if f.question_open and f.hands:
        return Effect.REFUSE, "question_open", "policy.reason.question_open"
    return None


def _mode(f: Facts) -> Proposal:
    cell = MODE_TABLE[f.category][f.mode]
    if cell == APPROVED_SITE:
        cell = Effect.DO if f.login_site_approved else Effect.ASK
    effect = Effect(cell)
    if effect is Effect.USER_ONLY:
        return effect, "user_only", "policy.reason.user_only"
    return effect, f"mode:{f.mode.value}", ""


def _new_app(f: Facts) -> Proposal:
    if f.mode is not Mode.AUTO:
        return Effect.ASK, "app:new", ""
    if f.new_app_suggestion is AppState.BLOCKED:
        return Effect.REFUSE, "app:new", "policy.reason.blocked"
    # Auto mode follows its own suggestion and tells the user; sensitive things still ask
    # (the mode table already asks for those).
    return Effect.DO, "app:new", ""


def _app(f: Facts) -> Proposal:
    effect = APP_TABLE[(f.app, f.proactive)]
    if effect is None:
        return _new_app(f)
    reason = "policy.reason.blocked" if f.app is AppState.BLOCKED else "policy.reason.not_on_its_own"
    return effect, f"app:{f.app.value}", reason if effect is Effect.REFUSE else ""


def _proactive(f: Facts) -> Proposal:
    if not f.proactive:
        return None
    if f.category is not Category.READ:
        return Effect.REFUSE, "proactive", "policy.reason.proactive_acts"
    effect = PROACTIVE_TABLE[f.mode]
    return effect, "proactive", "policy.reason.careful_no_look" if effect is Effect.REFUSE else ""


def _external_text(f: Facts) -> Proposal:
    # Text written by someone else is in the conversation: send, publish, install and
    # delete need a yes, even in auto mode and inside a recipe (plan 1105-1109).
    if f.external_text and f.category is Category.SEND_CHANGE:
        return Effect.ASK, "external_text", ""
    return None


def _rule(f: Facts) -> Proposal:
    if f.rule is None:
        return None
    return f.rule, f"rule:{f.rule_name}", "policy.reason.rule"


#: The checks, in order. Ties keep the first check's decided_by.
CHECKS: tuple[tuple[str, Callable[[Facts], Proposal]], ...] = (
    ("private", _private),
    ("locked", _locked),
    ("question_open", _question_open),
    ("mode", _mode),
    ("app", _app),
    ("proactive", _proactive),
    ("external_text", _external_text),
    ("rule", _rule),
)


def decide(f: Facts) -> Plan:
    best: tuple[Effect, str, str] = (Effect.DO, f"mode:{f.mode.value}", "")
    asks: set[str] = set()
    for name, check in CHECKS:
        proposal = check(f)
        if proposal is None:
            continue
        if proposal[0] is Effect.ASK:
            asks.add(name)
        if proposal[0] > best[0]:
            best = proposal
    effect, by, reason = best
    if f.proactive and effect in (Effect.ASK, Effect.COUNTDOWN):
        # The proactive look only offers: it never asks and never runs a countdown.
        effect, by, reason = Effect.REFUSE, "proactive", "policy.reason.proactive_acts"
    inform = f.app is AppState.NEW and f.mode is Mode.AUTO and effect is Effect.DO
    return Plan(effect, by, reason, frozenset(asks) if effect is Effect.ASK else frozenset(), inform)


# --------------------------------------------------------------------------- strictness

MODE_RANK: dict[Mode, int] = {Mode.AUTO: 0, Mode.BALANCED: 1, Mode.CAREFUL: 2}
#: apps.toml values; ``None`` = not in the file (a new app: asks first).
PERMISSION_RANK: dict[AppPermission | None, int] = {
    AppPermission.ALLOWED: 0,
    AppPermission.ON_REQUEST: 1,
    None: 2,
    AppPermission.BLOCKED: 3,
}
#: Sites: not in the file = no site restriction (it never asks per site, plan 328-330).
SITE_RANK: dict[AppPermission | None, int] = {
    None: 0,
    AppPermission.ALLOWED: 0,
    AppPermission.ON_REQUEST: 1,
    AppPermission.BLOCKED: 2,
}


def mode_loosens(old: Mode, new: Mode) -> bool:
    return MODE_RANK[new] < MODE_RANK[old]


def permission_loosens(old: AppPermission | None, new: AppPermission | None, *, site: bool = False) -> bool:
    rank = SITE_RANK if site else PERMISSION_RANK
    return rank[new] < rank[old]
