"""Core failure and recovery paths: quota reset hour, disk full, suspend, web reads logged."""

from __future__ import annotations

import asyncio
import time

import pytest
from acp import RequestError

from linux_jarvis.core import brain as brain_module
from linux_jarvis.core.api import Quota
from linux_jarvis.core.events import Resumed
from linux_jarvis.errors import JarvisError
from linux_jarvis.policy.types import Category, Decision, Origin, RequestContext

from .conftest import Harness


def cli_req() -> RequestContext:
    return RequestContext(origin=Origin.CLI, language="en")


async def test_quota_error_says_the_local_reset_hour(core: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TZ", "<-03>3")  # UTC-3, like Brazil
    time.tzset()
    try:
        core.brain.quota = Quota(100.0, "2026-12-28T22:50:00+00:00")  # quota/status gives UTC
        error = core.brain._map_error(RequestError(-32003, "rate limited")).error
    finally:
        monkeypatch.delenv("TZ")
        time.tzset()
    assert "19:50" in error.what and "22:50" not in error.what


async def test_full_disk_fails_the_request_with_a_fix(core: Harness) -> None:
    conn = core.runner.store._db()
    pages = conn.execute("PRAGMA page_count").fetchone()[0]
    conn.execute(f"PRAGMA max_page_count = {pages}")  # SQLite answers SQLITE_FULL from now on
    with pytest.raises(JarvisError) as info:
        await core.runner.run("x" * 200_000, cli_req())
    assert info.value.code == "disk_full" and "Free some space" in info.value.fix
    assert not core.runner._lock.locked()  # the next request is not stuck


async def test_back_from_a_long_suspend_starts_the_conversation_again(
    core: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    await core.runner.run("hi", cli_req())
    asleep = 8 * 3600.0  # a night suspended: the boot clock counts it, monotonic does not
    monkeypatch.setattr("linux_jarvis.core.turn.idle_clock", lambda: brain_module.idle_clock() + asleep)
    core.ctx.bus.post(Resumed())
    for _ in range(100):
        if len(core.received("new_session")) == 2:
            break
        await asyncio.sleep(0.05)
    assert len(core.received("new_session")) == 2 and core.received("close_session")


async def test_web_reads_go_to_the_action_log(core: Harness) -> None:
    result = await core.runner.run("WEB", cli_req())
    web = [(a, v, o) for a, v, o in core.ctx.policy.records if a.tool == "web"]  # type: ignore[attr-defined]
    assert len(web) == 1, core.ctx.policy.records  # type: ignore[attr-defined]
    action, verdict, outcome = web[0]
    assert action.category is Category.READ and action.summary == "WebFetch https://example.com"
    assert (verdict.allowed, verdict.decision, verdict.decided_by) == (True, Decision.AUTO, "claude-builtin")
    assert outcome is not None and outcome.ok and result.state == "done"
