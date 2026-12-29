"""Plumbing shared by the 11 tools: the host, the policy gate and the error guard.

Every tool body follows the same shape::

    @tool
    async def forget(id: str) -> ToolResult:
        item = ...                                  # read-only preparation
        action = Action("forget", Category.EDIT, f"forget {id}")
        return await authorized(action, lambda: _do_forget(id))

``authorized`` asks policy first and records the outcome; ``@tool`` turns any
exception into ``ok: false`` text. Owner: foundation (K02). Shared contract.
"""

from __future__ import annotations

import contextlib
import contextvars
import functools
import inspect
import logging
from collections.abc import Awaitable, Callable, Iterator, Mapping
from dataclasses import dataclass, replace
from typing import Any, Protocol

from linux_jarvis import errors
from linux_jarvis.core.events import Cancelled, EventBus, LoopTimeout, RequestStep
from linux_jarvis.desktop.api import WindowInfo
from linux_jarvis.integrations.browser.api import host_of as _host_of
from linux_jarvis.paths import Paths
from linux_jarvis.policy.types import Action, Outcome, PolicyEngine, RequestContext
from linux_jarvis.tools.backends import Backends
from linux_jarvis.tools.result import ToolResult, fail, from_error, shorten

log = logging.getLogger(__name__)


class ToolHost(Protocol):
    """What the tools need from the daemon. ``DaemonContext`` satisfies it."""

    @property
    def paths(self) -> Paths: ...

    @property
    def backends(self) -> Backends: ...

    @property
    def policy(self) -> PolicyEngine: ...

    @property
    def bus(self) -> EventBus: ...

    def current_request(self) -> RequestContext | None: ...


_host: ToolHost | None = None
_request_override: contextvars.ContextVar[RequestContext | None] = contextvars.ContextVar(
    "jarvis_tool_request", default=None
)
_approval: contextvars.ContextVar[str | None] = contextvars.ContextVar("jarvis_tool_approval", default=None)


def install(host: ToolHost | None) -> None:
    """Called once by the daemon (and by tests)."""
    global _host
    _host = host


def host() -> ToolHost:
    if _host is None:
        raise errors.internal("tools used before the daemon installed them")
    return _host


def request() -> RequestContext | None:
    """The request a tool call belongs to: an in-process override, else core's current turn."""
    override = _request_override.get()
    if override is not None:
        return override
    return host().current_request()


def require_request() -> RequestContext:
    req = request()
    if req is None:
        raise errors.JarvisError(
            "no request is running, so nothing can be authorized",
            "Wait for the user's request.",
            code="no_request",
        )
    return req


async def site_of(window: WindowInfo) -> str | None:
    """Host of the browser tab shown in ``window`` (None for other apps or when unknown)."""
    try:
        url = await host().backends.browser.current_url(window)
    except errors.JarvisError:
        return None
    return host_of(url)


def host_of(url: str | None) -> str | None:
    """Lowercase punycode host, as the vault compares it; None for about:, data:, mailto:..."""
    return _host_of(url)


@contextlib.contextmanager
def using_request(req: RequestContext) -> Iterator[None]:
    """Run in-process tool calls (recipes, direct commands, schedule) for ``req``."""
    token = _request_override.set(req)
    try:
        yield
    finally:
        _request_override.reset(token)


@contextlib.contextmanager
def approving(token: str | None) -> Iterator[None]:
    """Every action authorized inside carries ``details["approved"] = token``: the token
    ``policy.approve_list`` returned for one yes to a whole list (a recipe's steps, the
    end-of-meeting list). Policy still checks it: same turn, not expired, no stricter
    than the list. Tasks started inside inherit it (contextvars), so start none that
    outlive the list. ``None`` stamps nothing."""
    reset = _approval.set(token)
    try:
        yield
    finally:
        _approval.reset(reset)


def stamp_approval(action: Action) -> Action:
    """``action`` with the token of the ``approving`` block around it, if any. Every place
    that authorizes calls it: ``authorized`` and the user's MCP servers' backend."""
    token = _approval.get()
    if token and "approved" not in action.details:
        return replace(action, details={**action.details, "approved": token})
    return action


def long_text(text: str, tool_name: str) -> str:
    return shorten(text, tool=tool_name, outputs_dir=host().paths.outputs_dir)


@dataclass(frozen=True)
class Done:
    """What ``perform`` returns when it has an undo payload or a better log summary."""

    result: ToolResult
    undo: Mapping[str, Any] | None = None
    summary: str = ""


NEXT_REFUSED = "Tell the user it was not allowed and stop. Do not try another way."


async def authorized(action: Action, perform: Callable[[], Awaitable[ToolResult | Done]]) -> ToolResult:
    """Policy gate: authorize, run ``perform`` only if allowed, record, emit a step."""
    req = request()
    if req is None:
        return fail("no request is running, so nothing can be authorized", "Wait for the user's request.")
    h = host()
    action = replace(
        action,
        external_text=action.external_text or req.external_text,
        proactive=action.proactive or req.proactive,
    )
    action = stamp_approval(action)
    verdict = await h.policy.authorize(action, req)
    if not verdict.allowed:
        await h.policy.record(action, verdict, None, req)
        h.bus.post(RequestStep(turn_id=req.turn_id, ok=False, text=action.summary, tool=action.tool))
        return fail(verdict.reason or "not allowed", NEXT_REFUSED)
    req.cancel.check()
    outcome_ok = False
    try:
        done = await perform()
        if isinstance(done, ToolResult):
            done = Done(done)
        outcome_ok = done.result.ok
        await h.policy.record(action, verdict, Outcome(done.result.ok, done.summary or action.summary, done.undo), req)
        return done.result
    except BaseException:
        if not outcome_ok:
            await h.policy.record(action, verdict, Outcome(False, action.summary), req)
        raise
    finally:
        h.bus.post(RequestStep(turn_id=req.turn_id, ok=outcome_ok, text=action.summary, tool=action.tool))


def guard(fn: Callable[..., Awaitable[ToolResult]]) -> Callable[..., Awaitable[ToolResult]]:
    """Turn every exception into an ``ok: false`` ToolResult."""

    @functools.wraps(fn)
    async def guarded(*args: Any, **kwargs: Any) -> ToolResult:
        try:
            return await fn(*args, **kwargs)
        except errors.JarvisError as exc:
            return from_error(exc)
        except Cancelled:
            return fail("cancelled by the user", "Stop and say it was cancelled.")
        except LoopTimeout:
            return fail("the app did not respond in time", "Try once more, then change approach.")
        except TimeoutError:
            return fail("it took too long", "Try once more, then change approach.")
        except Exception as exc:
            log.exception("tool %s failed", getattr(fn, "__name__", fn))
            return fail(f"internal error: {type(exc).__name__}", "Tell the user; suggest jarvis doctor --report.")

    return guarded


def tool(fn: Callable[..., Awaitable[ToolResult]]) -> Callable[..., Awaitable[Any]]:
    """Decorator for a tool body returning ToolResult.

    The returned function returns what MCP sends to Claude (text, plus an image block
    when ``ToolResult.image`` is set) and keeps the original signature, so the MCP
    library builds the schema from it. The guarded ToolResult version is available
    as ``.result`` for in-process calls.
    """
    guarded = guard(fn)

    @functools.wraps(fn)
    async def as_text(*args: Any, **kwargs: Any) -> Any:
        result = await guarded(*args, **kwargs)
        if result.image:
            from mcp.server.mcpserver import Image

            return [result.to_text(), Image(path=result.image)]
        return result.to_text()

    # Python 3.13+ strips the docstring's indentation when compiling and 3.12 does not:
    # the description Claude reads (and its 5000-character budget) must not depend on it.
    as_text.__doc__ = inspect.cleandoc(fn.__doc__ or "")
    as_text.result = guarded  # type: ignore[attr-defined]
    return as_text
