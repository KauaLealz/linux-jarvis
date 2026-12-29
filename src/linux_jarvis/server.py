"""Daemon side of the socket protocol: the server and the command registry.

Modules register commands in their subsystem's ``start``::

    async def on_listen(req: Request, reply: Reply) -> dict:
        await reply.event("line", speaker=None, text="...")   # stream
        answer = await reply.ask("Listen to this call?", {"App": "Meet"})
        return {"listening": answer.yes}                     # -> done.data

    ctx.commands.add("listen", on_listen)

Raise ``JarvisError`` to answer ``done(state="failed")`` with what + fix. To end with
``done(state="cancelled")``, raise ``asyncio.CancelledError`` or return None once
``reply.cancelled`` is set. Every
request carries ``req.peer`` (SO_PEERCRED + cgroup): policy refuses loosening
requests whose ``req.peer.from_jarvis`` is true. Wire format: protocol.py.

Owner: foundation (K02). Shared contract.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import logging
import os
import socket
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from linux_jarvis import errors, protocol
from linux_jarvis.policy.types import NO_ANSWER, Answer, AskChannel, Question
from linux_jarvis.protocol import PeerInfo

log = logging.getLogger(__name__)

#: Commands of the plan's command table -> the subsystem that registers them. A known
#: command with no handler yet answers "not part of this build yet" (i18n key
#: ``feature.<cmd>``) instead of "unknown command".
KNOWN_COMMANDS: dict[str, str] = {
    "ping": "daemon",
    "status": "daemon",
    "quit": "daemon",
    "stop": "daemon",
    "mute": "daemon",
    "doctor": "daemon",
    "ask": "core",
    "talk": "voice",
    "mode": "policy",
    "apps": "policy",
    "log": "policy",
    "undo": "policy",
    "listen": "audio.capture",
    "watch": "watch",
    "memory": "memory",
    "mcp": "integrations.mcp",
    "rules": "integrations.mcp",
    "setup": "setup",
    "doctor_report": "setup",
    "hook": "shell",
    "reminders": "schedule",
}

#: Seconds a handler gets to finish after a cancel before its task is cancelled.
CANCEL_GRACE = 3.0


@dataclass
class Request:
    cmd: str
    args: dict[str, Any]
    peer: PeerInfo
    tty: bool = False

    def arg(self, name: str, default: Any = None) -> Any:
        return self.args.get(name, default)


class Reply:
    """The client end of one request: stream events, ask questions, see cancels."""

    def __init__(self, writer: asyncio.StreamWriter) -> None:
        self._writer = writer
        self._ask_ids = itertools.count(1)
        self._pending: dict[int, asyncio.Future[str]] = {}
        self.cancelled = asyncio.Event()  # Ctrl+C or connection closed
        self.closed = False
        self._lock = asyncio.Lock()

    async def send(self, message: dict[str, Any]) -> None:
        if self.closed:
            return
        async with self._lock:
            try:
                self._writer.write(protocol.encode(message))
                await self._writer.drain()
            except (ConnectionError, RuntimeError):
                self._lost()

    async def event(self, ev: str, **fields: Any) -> None:
        await self.send(protocol.event(ev, **fields))

    async def say(self, text: str, show: str = "") -> None:
        await self.event(protocol.EV_SAY, text=text, **({"show": show} if show else {}))

    async def step(self, ok: bool, text: str) -> None:
        await self.event(protocol.EV_STEP, ok=ok, text=text)

    async def ask(
        self,
        title: str,
        fields: dict[str, str] | None = None,
        *,
        timeout: float = protocol.ASK_TIMEOUT,
        options: tuple[str, ...] = ("yes", "no"),
    ) -> Answer:
        """Show a question in the client's terminal. "no" on timeout, cancel or disconnect."""
        if self.closed:
            return NO_ANSWER
        ask_id = next(self._ask_ids)
        fut: asyncio.Future[str] = asyncio.get_running_loop().create_future()
        self._pending[ask_id] = fut
        await self.event(
            protocol.EV_ASK, id=ask_id, title=title, timeout=timeout, fields=fields or {}, options=list(options)
        )
        cancel_wait = asyncio.ensure_future(self.cancelled.wait())
        try:
            done, _ = await asyncio.wait({fut, cancel_wait}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
            if fut in done:
                value = fut.result()
                return Answer(value if value in options else options[-1])
            return NO_ANSWER
        finally:
            cancel_wait.cancel()
            self._pending.pop(ask_id, None)

    def _answer(self, ask_id: Any, value: Any) -> None:
        fut = self._pending.get(ask_id) if isinstance(ask_id, int) else None
        if fut is not None and not fut.done():
            fut.set_result(str(value))

    def _lost(self) -> None:
        self.closed = True
        self.cancelled.set()


class ReplyAskChannel(AskChannel):
    """AskChannel for CLI requests: the question appears in the terminal that asked."""

    def __init__(self, reply: Reply) -> None:
        self.reply = reply

    async def ask(self, question: Question) -> Answer:
        return await self.reply.ask(
            question.title, dict(question.fields), timeout=question.timeout, options=question.options
        )


Handler = Callable[[Request, Reply], Awaitable[Any]]


@dataclass
class CommandRegistry:
    _handlers: dict[str, Handler] = field(default_factory=dict)

    def add(self, name: str, handler: Handler, *, replace: bool = False) -> None:
        if name in self._handlers and not replace:
            raise ValueError(f"command {name!r} is already registered")
        self._handlers[name] = handler

    def command(self, name: str, *, replace: bool = False) -> Callable[[Handler], Handler]:
        """Decorator form: ``@ctx.commands.command("listen")``."""

        def decorator(fn: Handler) -> Handler:
            self.add(name, fn, replace=replace)
            return fn

        return decorator

    def remove(self, name: str) -> None:
        self._handlers.pop(name, None)

    def get(self, name: str) -> Handler | None:
        return self._handlers.get(name)

    def names(self) -> list[str]:
        return sorted(self._handlers)


class SocketServer:
    """asyncio Unix-socket server, one request per connection."""

    def __init__(self, path: Path, registry: CommandRegistry, *, own_pid: int | None = None) -> None:
        self.path = path
        self.registry = registry
        self.own_pid = own_pid or os.getpid()
        self.own_cgroup = protocol.read_cgroup("self")
        self._server: asyncio.Server | None = None
        self._tasks: set[asyncio.Task[None]] = set()

    async def start(self) -> None:
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.path.exists() or self.path.is_symlink():
            if await self._alive():
                raise errors.already_running()
            self.path.unlink()
        old = os.umask(0o177)
        try:
            self._server = await asyncio.start_unix_server(
                self._handle, path=os.fspath(self.path), limit=protocol.MAX_LINE
            )
        finally:
            os.umask(old)
        os.chmod(self.path, 0o600)

    async def _alive(self) -> bool:
        try:
            _, writer = await asyncio.wait_for(asyncio.open_unix_connection(os.fspath(self.path)), 0.5)
        except (OSError, TimeoutError):
            return False
        writer.close()
        return True

    async def close(self) -> None:
        if self._server is not None:
            self._server.close()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self._server.wait_closed(), 1)
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        with contextlib.suppress(FileNotFoundError):
            self.path.unlink()

    def _peer(self, writer: asyncio.StreamWriter) -> PeerInfo:
        sock: socket.socket = writer.get_extra_info("socket")
        pid, uid, gid = protocol.peer_credentials(sock)
        return protocol.classify_peer(pid, uid, gid, own_pid=self.own_pid, own_cgroup=self.own_cgroup)

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        if task is not None:
            self._tasks.add(task)
        reply = Reply(writer)
        try:
            await self._serve(reader, writer, reply)
        except Exception:
            log.exception("socket connection failed")
        finally:
            if task is not None:
                self._tasks.discard(task)
            with contextlib.suppress(Exception):
                writer.close()

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, reply: Reply) -> None:
        peer = self._peer(writer)
        if peer.uid != os.getuid():
            log.warning("refused connection from uid %s", peer.uid)
            return
        try:
            first = await reader.readline()
            cmd, args = protocol.validate_request(protocol.decode(first))
        except (protocol.ProtocolError, ValueError, asyncio.LimitOverrunError):
            await reply.send(protocol.done(protocol.STATE_FAILED, error=errors.protocol_error().to_wire()))
            return
        req = Request(cmd=cmd, args=args, peer=peer, tty=bool(args.get("tty", False)))
        handler = self.registry.get(cmd)
        if handler is None:
            err = errors.unknown_command(cmd) if cmd not in KNOWN_COMMANDS else errors.not_built(f"feature.{cmd}")
            await reply.send(protocol.done(protocol.STATE_FAILED, error=err.to_wire()))
            return
        log.debug("request %s from pid %s (%s)", cmd, peer.pid, peer.cgroup)
        work = asyncio.ensure_future(handler(req, reply))
        listener = asyncio.ensure_future(self._listen(reader, reply))
        try:
            await self._finish(work, listener, reply)
        finally:
            listener.cancel()
            await asyncio.gather(listener, return_exceptions=True)

    async def _listen(self, reader: asyncio.StreamReader, reply: Reply) -> None:
        """Read answers and cancels while the handler runs."""
        while True:
            try:
                line = await reader.readline()
            except (ConnectionError, ValueError, asyncio.LimitOverrunError):
                line = b""
            if not line:
                reply._lost()
                return
            try:
                msg = protocol.decode(line)
            except protocol.ProtocolError:
                continue
            if msg.get("cancel"):
                reply.cancelled.set()
            elif "answer" in msg:
                reply._answer(msg.get("answer"), msg.get("value"))

    async def _finish(self, work: asyncio.Future[Any], listener: asyncio.Future[None], reply: Reply) -> None:
        cancel_wait = asyncio.ensure_future(reply.cancelled.wait())
        try:
            await asyncio.wait({work, cancel_wait}, return_when=asyncio.FIRST_COMPLETED)
            if not work.done():  # cancelled: give the handler a grace period to stop itself
                # asyncio.wait, not wait_for(shield(work)): a handler that ends by raising
                # CancelledError must still get its done line, not cancel this task.
                await asyncio.wait({work}, timeout=CANCEL_GRACE)
                if not work.done():
                    work.cancel()
                await asyncio.gather(work, return_exceptions=True)
        finally:
            cancel_wait.cancel()
        if work.cancelled():
            await reply.send(protocol.done(protocol.STATE_CANCELLED))
            return
        exc = work.exception()
        if isinstance(exc, errors.JarvisError):
            await reply.send(protocol.done(protocol.STATE_FAILED, error=exc.to_wire()))
        elif exc is not None:
            log.error("command handler failed", exc_info=exc)
            await reply.send(protocol.done(protocol.STATE_FAILED, error=errors.internal(type(exc).__name__).to_wire()))
        else:
            result = work.result()
            state = protocol.STATE_CANCELLED if reply.cancelled.is_set() and result is None else protocol.STATE_DONE
            await reply.send(protocol.done(state, data=result))
