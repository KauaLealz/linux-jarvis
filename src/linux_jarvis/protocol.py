"""The jarvis <-> jarvisd socket protocol (plan lines 2481-2502).

Unix socket at ``$XDG_RUNTIME_DIR/jarvis.sock``, mode 0600. One JSON object per line,
UTF-8, at most ``MAX_LINE`` bytes::

    client -> daemon   {"v": 1, "cmd": "ask", "text": "...", "tty": true}   first line: the request
    daemon -> client   {"ev": "say", "text": "..."}                         zero or more events
                       {"ev": "step", "ok": true, "text": "..."}
                       {"ev": "ask", "id": 7, "title": "...", "timeout": 60, "fields": {...}}
    client -> daemon   {"answer": 7, "value": "yes"}                        answer to an ask
                       {"cancel": true}                                     Ctrl+C: cancel only this request
    daemon -> client   {"ev": "done", "state": "done", "data": {...}}       always last
                       {"ev": "done", "state": "failed", "error": {"code", "what", "fix"}}

Other request fields are the command's arguments (flat). Other event names a command
may stream: "log" (a log line), "line" (a transcript line), "state" (a status change).
Closing the connection counts as ``{"cancel": true}``.

Stdlib only: ``jarvis stop`` and ``jarvis mute`` import just this module, open the
socket, send one line and exit (~20 ms). Owner: foundation (K02). Shared contract.
"""

from __future__ import annotations

import contextlib
import json
import os
import socket
import struct
from pathlib import Path
from typing import Any, NamedTuple

from linux_jarvis import brand, errors

VERSION = 1
MAX_LINE = 1 << 20  # 1 MiB

EV_SAY = "say"
EV_STEP = "step"
EV_ASK = "ask"
EV_DONE = "done"
EV_LOG = "log"
EV_LINE = "line"
EV_STATE = "state"

STATE_DONE = "done"
STATE_CANCELLED = "cancelled"
STATE_FAILED = "failed"
DONE_STATES = (STATE_DONE, STATE_CANCELLED, STATE_FAILED)

ASK_TIMEOUT = 60.0  # seconds; no answer = "no" (plan I5)
#: How long ``jarvis _hook`` waits for the daemon. Shell waits 10 s less for the user's
#: click (claude_code.PERMISSION_TIMEOUT), so Claude Code can show its own dialog.
HOOK_TIMEOUT = 150.0


class ProtocolError(ValueError):
    pass


# --------------------------------------------------------------------------- framing


def encode(message: dict[str, Any]) -> bytes:
    data = json.dumps(message, ensure_ascii=False, separators=(",", ":"), default=str)
    if "\n" in data:  # json.dumps escapes newlines inside strings; this is a guard
        raise ProtocolError("encoded message contains a newline")
    raw = data.encode() + b"\n"
    if len(raw) > MAX_LINE:
        raise ProtocolError(f"message is {len(raw)} bytes, over {MAX_LINE}")
    return raw


def decode(line: bytes | str) -> dict[str, Any]:
    if isinstance(line, bytes):
        if len(line) > MAX_LINE:
            raise ProtocolError("line too long")
        line = line.decode("utf-8", errors="replace")
    try:
        obj = json.loads(line)
    except json.JSONDecodeError as exc:
        raise ProtocolError(f"not JSON: {exc}") from exc
    if not isinstance(obj, dict):
        raise ProtocolError("a message must be a JSON object")
    return obj


def request(cmd: str, **args: Any) -> dict[str, Any]:
    if "v" in args or "cmd" in args:
        raise ProtocolError("'v' and 'cmd' are reserved")
    return {"v": VERSION, "cmd": cmd, **args}


def event(ev: str, **fields: Any) -> dict[str, Any]:
    return {"ev": ev, **fields}


def done(state: str = STATE_DONE, *, data: Any = None, error: dict[str, str] | None = None) -> dict[str, Any]:
    if state not in DONE_STATES:
        raise ProtocolError(f"bad done state {state!r}")
    msg: dict[str, Any] = {"ev": EV_DONE, "state": state}
    if data is not None:
        msg["data"] = data
    if error is not None:
        msg["error"] = error
    return msg


def answer(ask_id: int, value: str) -> dict[str, Any]:
    return {"answer": ask_id, "value": value}


CANCEL: dict[str, Any] = {"cancel": True}


def validate_request(msg: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """Return ``(cmd, args)`` of a first line, or raise ProtocolError."""
    if msg.get("v") != VERSION:
        raise ProtocolError(f"unsupported protocol version {msg.get('v')!r}")
    cmd = msg.get("cmd")
    if not isinstance(cmd, str) or not cmd:
        raise ProtocolError("missing 'cmd'")
    return cmd, {k: v for k, v in msg.items() if k not in ("v", "cmd")}


# --------------------------------------------------------------------------- peer


class PeerInfo(NamedTuple):
    """Who is on the other end of a socket connection (SO_PEERCRED + /proc).

    ``from_jarvis`` is true when the client runs inside the daemon's own service
    cgroup, inside a terminal unit the daemon spawned (``brand.TERMINAL_UNIT_PREFIX``),
    or descends from the daemon process. Policy refuses permission-loosening requests
    when it is true (plan 1906-1909): checking only the parent process is not enough,
    a ``setsid`` command escapes it. (A NamedTuple to keep the fast path light.)
    """

    pid: int
    uid: int
    gid: int
    cgroup: str
    from_jarvis: bool
    reason: str = ""  # why from_jarvis is true: "service-cgroup", "terminal-unit", "descendant"


def peer_credentials(sock: socket.socket) -> tuple[int, int, int]:
    """(pid, uid, gid) of the peer of a connected AF_UNIX socket."""
    fmt = "3i"
    raw = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize(fmt))
    pid, uid, gid = struct.unpack(fmt, raw)
    return pid, uid, gid


def read_cgroup(pid: int | str = "self") -> str:
    """The cgroup v2 path of a process ("/user.slice/.../jarvis.service"), "" if unknown."""
    try:
        text = Path(f"/proc/{pid}/cgroup").read_text()
    except OSError:
        return ""
    for line in text.splitlines():
        if line.startswith("0::"):
            return line[3:].strip()
    return ""


def parent_pid(pid: int) -> int | None:
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return None
    # comm may contain spaces and parentheses: split after the last ')'
    fields = stat[stat.rfind(")") + 2 :].split()
    try:
        return int(fields[1])
    except (IndexError, ValueError):
        return None


def is_descendant(pid: int, ancestor: int, max_depth: int = 64) -> bool:
    current: int | None = pid
    for _ in range(max_depth):
        if current is None or current <= 1:
            return False
        if current == ancestor:
            return True
        current = parent_pid(current)
    return False


def is_service_cgroup(cgroup: str) -> bool:
    """True when ``cgroup`` is (inside) the daemon's systemd unit."""
    return any(part == brand.SERVICE_UNIT for part in cgroup.split("/"))


def classify_peer(
    pid: int,
    uid: int,
    gid: int,
    *,
    own_pid: int,
    own_cgroup: str,
    cgroup: str | None = None,
) -> PeerInfo:
    cg = read_cgroup(pid) if cgroup is None else cgroup
    parts = cg.split("/")
    reason = ""
    if own_cgroup and is_service_cgroup(own_cgroup) and (cg == own_cgroup or cg.startswith(own_cgroup + "/")):
        reason = "service-cgroup"
    elif any(p.startswith(brand.TERMINAL_UNIT_PREFIX) for p in parts):
        reason = "terminal-unit"
    elif pid != own_pid and is_descendant(pid, own_pid):
        reason = "descendant"
    return PeerInfo(pid=pid, uid=uid, gid=gid, cgroup=cg, from_jarvis=bool(reason), reason=reason)


# --------------------------------------------------------------------------- client


def socket_path() -> Path:
    from linux_jarvis import paths

    return paths.resolve().socket


class Client:
    """Blocking client used by the CLI. One connection = one request."""

    def __init__(self, path: Path | None = None, *, timeout: float | None = 5.0) -> None:
        self.path = path or socket_path()
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(timeout)
        try:
            self.sock.connect(os.fspath(self.path))
        except (FileNotFoundError, ConnectionRefusedError) as exc:
            self.sock.close()
            raise errors.daemon_not_running() from exc
        except TimeoutError as exc:
            self.sock.close()
            raise errors.daemon_busy(timeout or 0) from exc
        self._buf = b""

    def __enter__(self) -> Client:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def settimeout(self, timeout: float | None) -> None:
        self.sock.settimeout(timeout)

    def send(self, message: dict[str, Any]) -> None:
        self.sock.sendall(encode(message))

    def read(self) -> dict[str, Any] | None:
        """Next message, or None when the daemon closed the connection."""
        while b"\n" not in self._buf:
            try:
                chunk = self.sock.recv(65536)
            except TimeoutError as exc:
                raise errors.daemon_busy(self.sock.gettimeout() or 0) from exc
            if not chunk:
                return None
            self._buf += chunk
            if len(self._buf) > MAX_LINE:
                raise errors.protocol_error()
        line, self._buf = self._buf.split(b"\n", 1)
        try:
            return decode(line)
        except ProtocolError as exc:
            raise errors.protocol_error() from exc

    def close(self) -> None:
        with contextlib.suppress(OSError):
            self.sock.close()


def call(cmd: str, *, path: Path | None = None, timeout: float = 5.0, **args: Any) -> Any:
    """Send one command, ignore streamed events, return ``done.data``.

    Raises ``JarvisError`` (daemon not running, busy, or the command's own error).
    """
    with Client(path, timeout=timeout) as client:
        client.send(request(cmd, **args))
        while True:
            msg = client.read()
            if msg is None:
                raise errors.protocol_error()
            if msg.get("ev") == EV_DONE:
                if msg.get("state") == STATE_FAILED:
                    raise errors.JarvisError.from_wire(msg.get("error"))
                return msg.get("data")
