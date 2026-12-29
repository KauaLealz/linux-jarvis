"""Is the accessibility bus usable?

libatspi aborts the whole process (dbind-ERROR, not an exception) when its bus is
unreachable, so every ``Atspi.init`` (desktop, watch's typing listener) comes after this
check. The bus can be gone while org.a11y.Bus still hands out its address: its socket file
removed under a running at-spi-bus-launcher (acceptance on the real session, 2026-12-29).
Owner: foundation.
"""

from __future__ import annotations

import logging
import socket

log = logging.getLogger(__name__)


def address_reachable(address: str) -> bool:
    """A D-Bus address (``unix:path=...`` or ``unix:abstract=...``, ``;``-separated) whose
    socket accepts a connection."""
    for part in address.split(";"):
        kind, _, rest = part.partition(":")
        params = dict(p.split("=", 1) for p in rest.split(",") if "=" in p)
        target = params.get("path") or ("\0" + params["abstract"] if "abstract" in params else "")
        if kind != "unix" or not target:
            continue
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(1.0)
        try:
            sock.connect(target)
            return True
        except OSError as exc:
            log.warning("accessibility bus %s unreachable: %s", target.lstrip("\0"), exc)
        finally:
            sock.close()
    return False


def reachable_sync() -> bool:
    """Blocking check for the GLib thread: ask org.a11y.Bus for the address, then connect."""
    try:
        from gi.repository import Gio, GLib  # type: ignore[import-not-found]

        conn = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        reply = conn.call_sync(
            "org.a11y.Bus",
            "/org/a11y/bus",
            "org.a11y.Bus",
            "GetAddress",
            None,
            GLib.VariantType.new("(s)"),
            Gio.DBusCallFlags.NONE,
            3000,
            None,
        )
    except Exception as exc:  # no session bus, no a11y service, no PyGObject
        log.warning("accessibility bus unknown: %s", exc)
        return False
    return address_reachable(str(reply.unpack()[0]))
