from __future__ import annotations

import re
from importlib import resources

import pytest

from linux_jarvis.paths import Paths
from linux_jarvis.policy import types as pt


def _check_values(column: str) -> set[str]:
    sql = (resources.files("linux_jarvis.memory") / "schema.sql").read_text()
    m = re.search(rf"{column} TEXT[^,]*?CHECK \({column} IN \(([^)]*)\)\)", sql)
    assert m, column
    return {v.strip().strip("'") for v in m.group(1).split(",")}


def test_enums_match_the_sql_checks() -> None:
    assert {o.value for o in pt.Origin} == _check_values("origin")
    assert {d.value for d in pt.Decision} == _check_values("decision")


def test_enum_values_match_the_plan() -> None:
    assert [m.value for m in pt.Mode] == ["careful", "balanced", "auto"]
    assert [a.value for a in pt.AppPermission] == ["allowed", "on_request", "blocked"]
    assert [c.value for c in pt.Category] == [
        "read",
        "open",
        "edit",
        "send_change",
        "login",
        "sensitive",
        "user_only",
    ]


def test_strictest_and_stricter_only_tighten() -> None:
    assert pt.strictest() is pt.Category.READ
    assert pt.strictest(pt.Category.EDIT, pt.Category.READ, pt.Category.LOGIN) is pt.Category.LOGIN
    a = pt.Action("act", pt.Category.SEND_CHANGE, "send")
    assert a.stricter(pt.Category.READ).category is pt.Category.SEND_CHANGE
    assert a.stricter(pt.Category.USER_ONLY).category is pt.Category.USER_ONLY


def test_refusals_can_never_allow() -> None:
    with pytest.raises(ValueError):
        pt.Verdict(True, pt.Decision.REFUSED, "x")
    with pytest.raises(ValueError):
        pt.Verdict(True, pt.Decision.USER_ONLY, "x")


async def test_stub_policy_denies_by_default_and_records() -> None:
    engine = pt.StubPolicy()
    ctx = pt.RequestContext(origin=pt.Origin.CLI)
    action = pt.Action("look", pt.Category.READ, "read Firefox")
    verdict = await engine.authorize(action, ctx)
    assert not verdict.allowed and verdict.decision is pt.Decision.REFUSED and verdict.reason
    await engine.record(action, verdict, None, ctx)
    assert engine.records == [(action, verdict, None)]
    allowing = pt.StubPolicy(allow={pt.Category.READ})
    assert (await allowing.authorize(action, ctx)).allowed
    proactive = pt.Action("act", pt.Category.READ, "x", proactive=True)
    assert not (await allowing.authorize(proactive, ctx)).allowed


async def test_no_ask_channel_answers_no() -> None:
    answer = await pt.NoAskChannel().ask(pt.Question("Send?"))
    assert not answer.yes and answer.timed_out


def test_origin_given_as_text_becomes_the_enum() -> None:
    assert pt.RequestContext(origin="voice").origin is pt.Origin.VOICE  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        pt.RequestContext(origin="radio")  # type: ignore[arg-type]


def test_the_stub_is_not_a_running_policy(jpaths: Paths) -> None:
    from linux_jarvis.policy.engine import Engine

    stub = pt.StubPolicy()
    assert not isinstance(stub, pt.PolicyQueries) and not isinstance(stub, pt.PolicyControls)
    assert isinstance(Engine(jpaths), pt.PolicyControls)
    assert isinstance(Engine(jpaths), pt.PolicyQueries)
