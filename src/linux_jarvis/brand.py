"""The product name, in one place.

"Jarvis" is a name we may have to change before the public launch (trademark
note in the plan, section "Lançamento público"). Every user-facing string,
directory name, socket name, unit name and prompt placeholder takes it from here.
Owner: foundation (K02). Do not hard-code the name anywhere else.
"""

from __future__ import annotations

#: Name shown to the user and used in the prompts ("You are Jarvis, ...").
NAME = "Jarvis"
#: Lower-case slug: command name, XDG directory names, socket and tmux socket.
SLUG = "jarvis"
#: Distribution name on PyPI and the install directory under ~/.local/share.
DIST = "linux-jarvis"
#: Environment variable prefix (JARVIS_HOME, JARVIS_DEBUG, ...).
ENV_PREFIX = "JARVIS_"

#: systemd user unit of the daemon.
SERVICE_UNIT = f"{SLUG}.service"
#: Socket file name inside $XDG_RUNTIME_DIR.
SOCKET_NAME = f"{SLUG}.sock"
#: tmux server socket name (``tmux -L jarvis``).
TMUX_SOCKET = SLUG
#: Prefix of the transient systemd units the daemon spawns for terminals
#: (``systemd-run --user --unit=jarvis-terminal-<id>``). The socket server
#: treats a client inside one of these units as "from Jarvis itself".
TERMINAL_UNIT_PREFIX = f"{SLUG}-terminal-"
#: Prefix of transient units for apps the daemon opens.
APP_UNIT_PREFIX = f"{SLUG}-app-"
#: Name the daemon reports to PipeWire and parec (``--client-name``).
AUDIO_CLIENT_NAME = SLUG
#: Wake word the detector listens for.
WAKE_WORD = SLUG


def env(name: str) -> str:
    """Return the full environment variable name, e.g. ``env("HOME") -> "JARVIS_HOME"``."""
    return f"{ENV_PREFIX}{name}"
