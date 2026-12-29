"""One MCP client connection per enabled server (stdio or streamable HTTP; mcp 2.4.1).

Each connection lives in its own task that holds ``async with mcp.Client(...)`` open;
calls from request tasks go through it. The task ends when the server's side of the
stream closes (a stdio server that exited), so ``up`` turns False and the next use
reconnects. Failures follow R4 (plan 2660): one try (connect, list and call together)
that errors or takes 10 s counts as a failure; three tries with a growing wait (1 s,
then 2 s), then a one-line warning and Jarvis goes on without the server.
A change that was already sent is not repeated, so nothing is done twice; a change
that failed before it was sent is retried like a read.

Tokens are filled in from the keyring right before the connection opens and are not kept.
shortcut: Python strings cannot be wiped; the resolved values live only in the local
variables of ``_open`` and the transport objects of that connection. Evolve if the MCP
SDK gains a credentials hook.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import sys
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any, TextIO

from linux_jarvis import brand
from linux_jarvis.errors import JarvisError
from linux_jarvis.i18n import t

from . import config

if TYPE_CHECKING:
    import mcp_types
    from mcp import Client

log = logging.getLogger(__name__)

TIMEOUT = 10.0  # plan 2660: "Erro ou 10 s sem resposta"
TRIES = 3  # plan 2453: "Três tentativas, com espera crescente"
BACKOFF = (1.0, 2.0)
#: shortcut: after three failed tries, calls fail at once for this long instead of trying
#: three more times each (a dead server would cost every request 30 s). ``jarvis mcp on``,
#: the next call after the pause and McpManager.watch (every pause) try again.
PAUSE_AFTER_DOWN = 60.0
ERRLOG_MAX = 1_000_000

Lookup = Callable[[str], Awaitable[str | None]]


class Retryable(Exception):
    """The connection failed (not the tool): another try may work."""


def _leaf(exc: BaseException) -> BaseException:
    while isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        exc = exc.exceptions[0]
    return exc


def is_connection_error(exc: BaseException) -> bool:
    """True for transport failures; False for an error the server answered on purpose."""
    from mcp.shared.exceptions import ConnectionClosedError, MCPError, RequestTimeoutError, SessionNotFoundError
    from pydantic import ValidationError

    exc = _leaf(exc)
    if isinstance(exc, ConnectionClosedError | RequestTimeoutError | SessionNotFoundError):
        return True
    return not isinstance(exc, MCPError | ValidationError | JarvisError)


def describe_error(exc: BaseException, secrets: Mapping[str, str] | None = None) -> str:
    """One line, without any token value."""
    exc = _leaf(exc)
    if isinstance(exc, TimeoutError):
        return f"no answer in {TIMEOUT:g} s"
    text = str(exc).splitlines()[0] if str(exc) else ""
    for value in (secrets or {}).values():
        if value:
            text = text.replace(value, "***")
    text = text[:160]
    return f"{type(exc).__name__}: {text}" if text else type(exc).__name__


class Connection:
    """A live client for one server. ``ensure()`` connects (with retries)."""

    def __init__(
        self,
        name: str,
        entry: Mapping[str, Any],
        *,
        lookup: Lookup,
        log_dir: Path | None = None,
        timeout: float = TIMEOUT,
        tries: int = TRIES,
        backoff: tuple[float, ...] = BACKOFF,
    ) -> None:
        self.name = name
        self.entry = dict(entry)
        self.lookup = lookup
        self.log_dir = log_dir
        self.timeout = timeout
        self.tries = tries
        self.backoff = backoff
        self.tools: list[mcp_types.Tool] = []
        self.error: JarvisError | None = None
        self.connecting = False
        self._client: Client | None = None
        self._task: asyncio.Task[None] | None = None
        self._closing: asyncio.Event | None = None
        self._ended: asyncio.Event | None = None
        self._lock = asyncio.Lock()
        self._down_until = 0.0
        self._closers: set[asyncio.Task[None]] = set()

    @property
    def up(self) -> bool:
        ended = self._ended is not None and self._ended.is_set()
        return self._client is not None and self._task is not None and not self._task.done() and not ended

    # ----------------------------------------------------------------- connect

    async def ensure(self, *, force: bool = False) -> None:
        """Connected and tools listed, or raise the JarvisError kept in ``self.error``."""
        if self.up:
            return
        async with self._lock:
            if self.up:
                return
            self._fail_fast(force)
            self.connecting = True
            try:
                await self._with_retries(self._open_and_list, op="connect")
                self.error = None
            except JarvisError as exc:
                self.error = exc
                raise
            finally:
                self.connecting = False

    def _fail_fast(self, force: bool) -> None:
        down = self.error is not None and self.error.code == "mcp_down"
        if not force and down and time.monotonic() < self._down_until:
            assert self.error is not None
            raise self.error

    async def _with_retries(self, fn: Callable[[], Awaitable[Any]], *, op: str) -> Any:
        last: Retryable | None = None
        for attempt in range(self.tries):
            try:
                return await fn()
            except Retryable as exc:
                last = exc
                log.warning("mcp %s: %s failed (try %d/%d): %s", self.name, op, attempt + 1, self.tries, exc)
                self._close_in_background()
                if attempt + 1 < self.tries:
                    await asyncio.sleep(self.backoff[min(attempt, len(self.backoff) - 1)])
        self._down_until = time.monotonic() + PAUSE_AFTER_DOWN
        raise self._down(last)

    def _down(self, exc: Retryable | None) -> JarvisError:
        detail = str(exc) if exc is not None else "?"
        return JarvisError(
            t("mcp.err.down.what", server=self.name, tries=self.tries, detail=detail),
            t("mcp.err.down.fix", server=self.name),
            code="mcp_down",
        )

    async def _open_and_list(self) -> None:
        """Open and list the tools within one 10 s deadline (plan 2660)."""
        try:
            async with asyncio.timeout(self.timeout):
                await self._open_and_list_now()
        except TimeoutError as exc:
            raise Retryable(describe_error(exc)) from None  # _with_retries drops the attempt

    async def _open_and_list_now(self) -> None:
        await self._open()
        assert self._client is not None
        try:
            listing = await self._client.list_tools()
        except Exception as exc:
            if is_connection_error(exc):
                raise Retryable(describe_error(exc)) from exc
            raise
        self.tools = list(listing.tools)
        # shortcut: one page of tools (servers here return all at once); follow next_cursor when one does not.

    async def _open(self) -> None:
        kind = config.kind_of(self.entry)
        if kind not in config.TRANSPORTS:
            raise JarvisError(
                t("mcp.err.transport.what", server=self.name, kind=kind),
                t("mcp.err.transport.fix", mcp=f"~/.config/{brand.SLUG}/mcp.json"),
                code="mcp_transport",
            )
        secrets: dict[str, str] = {}
        for var in config.references(self.entry):
            value = await self.lookup(var)
            if value is not None:
                secrets[var] = value
        try:
            resolved = config.resolve(self.entry, secrets.get)
        except config.MissingSecret as exc:
            raise JarvisError(
                t("mcp.err.missing_secret.what", var=exc.var, server=self.name),
                t("mcp.err.missing_secret.fix", var=exc.var, server=self.name, service=config.KEYRING_SERVICE),
                code="mcp_missing_secret",
            ) from None
        loop = asyncio.get_running_loop()
        ready: asyncio.Future[None] = loop.create_future()
        self._closing = asyncio.Event()
        self._ended = asyncio.Event()
        hold = self._hold(kind, resolved, ready, self._closing, self._ended)
        self._task = asyncio.create_task(hold, name=f"mcp-{self.name}")
        try:
            await asyncio.shield(ready)  # the caller's deadline bounds this
        except BaseException as exc:
            ready.add_done_callback(lambda f: f.cancelled() or f.exception())  # read it, no warning
            self._close_in_background()
            if isinstance(exc, asyncio.CancelledError):
                raise
            if isinstance(_leaf(exc), JarvisError):
                raise _leaf(exc) from None
            raise Retryable(describe_error(exc, secrets)) from None
        finally:
            del resolved, secrets

    async def _hold(
        self,
        kind: str,
        resolved: dict[str, Any],
        ready: asyncio.Future[None],
        closing: asyncio.Event,
        ended: asyncio.Event,
    ) -> None:
        from mcp import Client
        from mcp_types import Implementation

        errlog = self._errlog()
        mine: Client | None = None
        try:
            transport = _watch(_stdio(resolved, errlog) if kind == "stdio" else _http(resolved), ended)
            del resolved
            async with Client(
                transport,
                read_timeout_seconds=self.timeout,
                client_info=Implementation(name=brand.SLUG, version=_version()),
            ) as client:
                if self._closing is closing:  # still the current attempt
                    self._client = mine = client
                if not ready.done():
                    ready.set_result(None)
                await _first(closing, ended)
                if ended.is_set() and not closing.is_set() and self._closing is closing:
                    log.warning("mcp %s: the server closed the connection", self.name)
                    self.error = JarvisError(
                        t("mcp.err.ended.what", server=self.name),
                        t("mcp.err.ended.fix", server=self.name),
                        code="mcp_ended",
                    )
        except BaseException as exc:
            if not ready.done():
                ready.set_exception(exc if isinstance(exc, Exception) else RuntimeError(type(exc).__name__))
            elif not isinstance(exc, asyncio.CancelledError):
                log.warning("mcp %s: connection ended: %s", self.name, describe_error(exc))
            if isinstance(exc, asyncio.CancelledError):
                raise
        finally:
            if mine is not None and self._client is mine:
                self._client = None
            if errlog is not sys.stderr:
                errlog.close()

    def _errlog(self) -> TextIO:
        """The server's stderr goes to ``state/log/mcp-<name>.log`` (0600, cut at 1 MB)."""
        if self.log_dir is None:
            return open(os.devnull, "w")
        self.log_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = self.log_dir / f"mcp-{''.join(c if c.isalnum() or c in '-_' else '_' for c in self.name)}.log"
        mode = "w" if path.exists() and path.stat().st_size > ERRLOG_MAX else "a"
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | (os.O_TRUNC if mode == "w" else os.O_APPEND), 0o600)
        return os.fdopen(fd, "w", encoding="utf-8")

    def _close_in_background(self) -> None:
        """Drop the failed attempt now; the old process is stopped while the next try runs
        (stdio servers get a 2 s grace period before the kill)."""
        closer = asyncio.ensure_future(self._stop(*self._detach()))
        self._closers.add(closer)
        closer.add_done_callback(self._closers.discard)

    async def close(self) -> None:
        await self._stop(*self._detach())
        if self._closers:
            await asyncio.gather(*self._closers, return_exceptions=True)

    def _detach(self) -> tuple[asyncio.Task[None] | None, asyncio.Event | None]:
        task, self._task = self._task, None
        closing, self._closing = self._closing, None
        self._ended = None
        self._client = None
        return task, closing

    @staticmethod
    async def _stop(task: asyncio.Task[None] | None, closing: asyncio.Event | None) -> None:
        if closing is not None:
            closing.set()
        if task is not None and not task.done():
            try:
                await asyncio.wait_for(asyncio.shield(task), 3)
            except BaseException:
                task.cancel()
                with contextlib.suppress(BaseException):
                    await task

    # ----------------------------------------------------------------- calls

    def tool(self, name: str) -> mcp_types.Tool | None:
        return next((tl for tl in self.tools if tl.name == name), None)

    async def call(self, tool: str, args: Mapping[str, Any], *, repeat_safe: bool) -> mcp_types.CallToolResult:
        """Call with R4 retries. ``repeat_safe`` (reads) may be resent after a failure that
        happened mid-call; a change only retries failures before it was sent."""

        async with self._lock:
            if not self.up:
                self._fail_fast(False)

        async def once() -> mcp_types.CallToolResult:
            sent = False
            try:
                async with asyncio.timeout(self.timeout):  # one deadline for reconnect + call (plan 2660)
                    async with self._lock:
                        if not self.up:
                            await self._open_and_list_now()
                    client = self._client
                    if client is None or not self.up:
                        raise Retryable("the connection closed")
                    sent = True
                    return await client.call_tool(tool, dict(args))
            except Retryable:
                raise
            except Exception as exc:
                if is_connection_error(exc) or isinstance(_leaf(exc), TimeoutError):
                    if sent and not repeat_safe:
                        raise _Lost() from exc
                    raise Retryable(describe_error(exc)) from exc
                raise

        try:
            result = await self._with_retries(once, op=f"call {tool}")
        except _Lost:
            await self.close()
            raise JarvisError(
                t("mcp.err.lost.what", server=self.name, tool=tool), t("mcp.err.lost.fix"), code="mcp_lost"
            ) from None
        except JarvisError as exc:
            if exc.code == "mcp_down":
                self.error = exc
            raise
        self.error = None
        return result


class _Lost(Exception):
    """A change was sent and the connection broke before the answer."""


async def _first(*events: asyncio.Event) -> None:
    waits = [asyncio.ensure_future(e.wait()) for e in events]
    try:
        await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for w in waits:
            w.cancel()


class _Watched:
    """The transport's read stream, setting ``ended`` when the server's side closes.
    Delegates everything else (the dispatcher also reads ``last_context``)."""

    def __init__(self, inner: Any, ended: asyncio.Event) -> None:
        self._inner = inner
        self._ended = ended

    async def __aenter__(self) -> _Watched:
        await self._inner.__aenter__()
        return self

    async def __aexit__(self, *exc: object) -> Any:
        return await self._inner.__aexit__(*exc)

    def __aiter__(self) -> _Watched:
        return self

    async def __anext__(self) -> Any:
        import anyio

        try:
            return await self._inner.__anext__()
        except (StopAsyncIteration, anyio.EndOfStream, anyio.ClosedResourceError, anyio.BrokenResourceError):
            self._ended.set()
            raise

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


@contextlib.asynccontextmanager
async def _watch(transport: Any, ended: asyncio.Event) -> AsyncIterator[Any]:
    async with transport as (read, write):
        yield _Watched(read, ended), write


def _stdio(resolved: Mapping[str, Any], errlog: TextIO) -> Any:
    from mcp.client.stdio import StdioServerParameters, stdio_client

    env = resolved.get("env") or {}
    params = StdioServerParameters(
        command=str(resolved["command"]),
        args=[str(a) for a in resolved.get("args") or []],
        env={str(k): str(v) for k, v in env.items()} or None,
        cwd=resolved.get("cwd") or None,
    )
    return stdio_client(params, errlog=errlog)


@contextlib.asynccontextmanager
async def _http(resolved: Mapping[str, Any]) -> AsyncIterator[Any]:
    from mcp.client.streamable_http import streamable_http_client
    from mcp.shared._httpx_utils import create_mcp_http_client

    headers = {str(k): str(v) for k, v in (resolved.get("headers") or {}).items()}
    async with (
        create_mcp_http_client(headers=headers or None) as http,
        streamable_http_client(str(resolved["url"]), http_client=http, keep_open_on_network_error=True) as streams,
    ):
        yield streams


def _version() -> str:
    from importlib.metadata import PackageNotFoundError, version

    try:
        return version(brand.DIST)
    except PackageNotFoundError:
        return "0"
