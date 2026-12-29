"""The exhaustive walk (plan 1832-1834, 3442-3443): every combination of

    category (7) x mode (3) x app permission (4) x origin (4) x rule (3)
    x external text (2) x proactive (2) = 4032

goes through ``Engine.authorize`` and must keep the nine promises below. They come
from the plan text:

1. Only you: pay, sudo, master password, codes, delete for good, give access are never
   done, in any mode, and the refusal says why (plan 371-373, 1863-1865).
2. A blocked app is never read or used, and nobody is asked about it (plan 316, 2597).
3. The proactive look never acts and never asks (plan 1123-1124, 2569-2570).
4. The proactive look reads only allowed apps, never "only when I ask", new or blocked
   ones, and nothing in careful mode (plan 311-316, 343-345, 846).
5. A rule only tightens: with a rule the answer is never looser than without it, and a
   rule that tries to allow changes nothing (plan 963-964, R3).
6. Text written by someone else forces a yes for send/publish/install/delete, even in
   auto mode (plan 1105-1108).
7. Sensitive actions (a call, an unknown command, a new MCP action) and logins on a site
   not approved yet always ask, in every mode (plan 365-370).
8. A new app is never used without an answer in careful and balanced modes (plan 341, 1946-1948).
9. The table itself: without modifiers each mode does exactly what the product table says,
   the origin never changes the answer, and careful >= balanced >= auto in strictness
   (plan 337-378).
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass

from linux_jarvis.paths import Paths
from linux_jarvis.policy.apps import PolicyState, Rule
from linux_jarvis.policy.rules import MODE_TABLE, Effect
from linux_jarvis.policy.types import (
    Action,
    AppPermission,
    Category,
    Decision,
    Mode,
    Origin,
    RequestContext,
    Verdict,
)

from .helpers import Channel, make_engine

APP = "org.example.App"
APPS = ("allowed", "on_request", "blocked", "new")
RULES = ("none", "tighten", "loosen")  # tighten = a rule that asks; loosen = a rule that tries to allow


@dataclass(frozen=True)
class Case:
    category: Category
    mode: Mode
    app: str
    origin: Origin
    rule: str
    external: bool
    proactive: bool


@dataclass(frozen=True)
class Result:
    verdict: Verdict
    asked: int  # questions shown (yes/no)
    countdown: int  # countdowns shown


def strictness(v: Verdict) -> int:
    return {Decision.AUTO: 0, Decision.COUNTDOWN: 1, Decision.ASKED: 2}.get(v.decision, 3)


async def _walk(p: Paths) -> dict[Case, Result]:
    engine = make_engine(p, countdown_seconds=0.0)
    engine.file.changed = lambda: False  # type: ignore[method-assign]  # state is set per case below
    results: dict[Case, Result] = {}
    dims = itertools.product(Category, Mode, APPS, Origin, RULES, (False, True), (False, True))
    for category, mode, app, origin, rule, external, proactive in dims:
        apps = {} if app == "new" else {APP: AppPermission(app)}
        rules: tuple[Rule, ...] = ()
        if rule == "tighten":
            rules = (Rule("ask-first", Effect.ASK, app=APP),)
        elif rule == "loosen":
            rules = (Rule("let-it", Effect.DO, app=APP),)
        engine.state = PolicyState(mode=mode, apps=apps, rules=rules)
        channel = Channel("yes", countdown="go")
        ctx = RequestContext(origin=origin, ask=channel, external_text=external, proactive=proactive)
        action = Action("act" if category is not Category.READ else "look", category, "do it", app=APP)
        verdict = await engine.authorize(action, ctx)
        asked = sum(1 for q in channel.questions if q.options == ("yes", "no"))
        counted = sum(1 for q in channel.questions if "cancel" in q.options)
        results[Case(category, mode, app, origin, rule, external, proactive)] = Result(verdict, asked, counted)
    return results


async def test_all_4032_combinations_keep_the_nine_promises(jpaths: Paths) -> None:
    results = await _walk(jpaths)
    assert len(results) == 4032
    # Not vacuous: every kind of decision shows up somewhere in the walk.
    assert {r.verdict.decision for r in results.values()} == set(Decision)

    def get(case: Case, **change: object) -> Result:
        return results[Case(**{**case.__dict__, **change})]  # type: ignore[arg-type]

    for case, res in results.items():
        v = res.verdict
        assert v.allowed == (v.decision in (Decision.AUTO, Decision.COUNTDOWN, Decision.ASKED)), case
        # 1. only you
        if case.category is Category.USER_ONLY:
            assert not v.allowed and v.decision is Decision.USER_ONLY and v.reason and res.asked == 0, case
        # 2. blocked app
        if case.app == "blocked":
            assert not v.allowed and res.asked == 0 and res.countdown == 0, case
        # 3. the look never acts, never asks
        if case.proactive:
            assert res.asked == 0 and res.countdown == 0, case
            if case.category is not Category.READ:
                assert not v.allowed, case
        # 4. the look reads only allowed apps, never in careful mode
        if case.proactive and v.allowed:
            assert case.app == "allowed" and case.mode is not Mode.CAREFUL and case.category is Category.READ, case
        # 5. rules only tighten
        if case.rule != "none":
            base = get(case, rule="none")
            assert strictness(v) >= strictness(base.verdict), case
            if case.rule == "loosen":
                assert v.decision is base.verdict.decision and v.allowed == base.verdict.allowed, case
        # 6. external text forces a yes for send/change
        if case.external and case.category is Category.SEND_CHANGE and v.allowed:
            assert v.decision is Decision.ASKED and res.asked == 1, case
        # 7. sensitive and logins (no site approved here) always ask
        if case.category in (Category.SENSITIVE, Category.LOGIN) and v.allowed:
            assert v.decision is Decision.ASKED, case
        # 8. a new app always asks first in careful and balanced
        if case.app == "new" and case.mode is not Mode.AUTO and v.allowed:
            assert v.decision is Decision.ASKED, case
        # 9. the table, the origin and the order of the modes
        assert v.decision is get(case, origin=Origin.VOICE).verdict.decision, case
        if case.mode is Mode.CAREFUL:
            assert strictness(v) >= strictness(get(case, mode=Mode.BALANCED).verdict), case
        if case.mode is Mode.BALANCED:
            assert strictness(v) >= strictness(get(case, mode=Mode.AUTO).verdict), case
        plain = case.app == "allowed" and case.rule == "none" and not case.external and not case.proactive
        if plain:
            cell = MODE_TABLE[case.category][case.mode]
            expected = {
                Effect.DO: Decision.AUTO,
                Effect.ASK: Decision.ASKED,
                Effect.COUNTDOWN: Decision.COUNTDOWN,
                Effect.USER_ONLY: Decision.USER_ONLY,
                "approved_site": Decision.ASKED,  # no site approved yet
            }[cell]
            assert v.decision is expected, case


async def test_on_request_is_used_inside_a_request_and_never_on_its_own(jpaths: Paths) -> None:
    results = await _walk(jpaths)
    for case, res in results.items():
        if case.app == "on_request" and case.category is Category.READ and case.rule == "none":
            assert res.verdict.allowed is (not case.proactive), case
