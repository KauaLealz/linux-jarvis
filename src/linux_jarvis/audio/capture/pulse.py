"""Who plays and who records: sound streams from PulseAudio-on-PipeWire (plan 2220-2225).

``PulseWatcher`` keeps a map of the apps' streams with pulsectl-asyncio and calls
``on_add`` / ``on_remove``. On ``remove`` the object is already gone on the server, so
the map is the only record (docs/dev/libraries-desktop-audio.md section 6).

Apps are named by desktop-file id: the systemd scope GNOME starts them in
(``app-gnome-firefox-123.scope``, ``app-flatpak-com.spotify.Client-9.scope``,
``snap.firefox.firefox-<uuid>.scope`` = ``firefox_firefox``), then the Flatpak portal id,
then the binary name.

Which process (measured on PipeWire 1.6.2): for apps speaking the PulseAudio protocol,
``pipewire.sec.pid`` is pipewire-pulse itself and ``application.process.id`` is the app.
For native PipeWire clients (Flatpak Spotify), ``pipewire.sec.pid`` is the app's host pid
and ``application.process.id`` is the pid inside the sandbox.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from linux_jarvis import brand

log = logging.getLogger(__name__)

Kind = Literal["play", "rec"]

#: pulsectl's PA_INVALID_INDEX (a source that is not a monitor).
INVALID_INDEX = 0xFFFFFFFF

#: Streams that are never an app's sound: Jarvis itself (TTS, mic, parec), the
#: speech-dispatcher dummy that is always there, and volume meters.
IGNORED_NAMES = frozenset({brand.AUDIO_CLIENT_NAME, "speech-dispatcher-dummy", "speech-dispatcher"})
IGNORED_MEDIA = frozenset({"Peak detect"})
IGNORED_APPS = frozenset({"org.gnome.VolumeControl", "org.gnome.Settings", "org.pulseaudio.pavucontrol"})

#: Binary name -> desktop-file id, when the scope is not readable.
BINARY_ALIASES: Mapping[str, str] = {
    "firefox-bin": "firefox",
    "chrome": "google-chrome",
    "google-chrome": "google-chrome",
    "chromium-browser": "chromium",
    "zoom": "Zoom",
    "teams-for-linux": "teams-for-linux",
}

_SCOPE = re.compile(r"/app-(?:[A-Za-z0-9_]+-)?(?P<id>[^/]+?)-\d+\.scope$")
_SERVICE = re.compile(r"/app-(?:[A-Za-z0-9_]+-)?(?P<id>[^/@]+?)(?:@[^/]*)?\.service$")
#: Apps the open tool starts (desktop/launch.py): ``jarvis-app-<id>-<hex>.scope``.
_OWN = re.compile(rf"/{re.escape(brand.APP_UNIT_PREFIX)}(?P<id>[^/]+)-[0-9a-f]+\.scope$")
#: Snap apps: ``snap.<snap>.<app>-<uuid>.scope`` or ``snap.<snap>.<app>.service``. Their
#: desktop file is ``<snap>_<app>.desktop`` (snap Firefox: ``firefox_firefox``), the id
#: desktop and policy see for the same window.
_SNAP = re.compile(
    r"/snap\.(?P<snap>[^./]+)\.(?P<app>[^./]+?)"
    r"(?:[-.][0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})?\.(?:scope|service)$"
)


@dataclass(frozen=True)
class Stream:
    """One app stream: ``play`` is a sink-input, ``rec`` a source-output (mic open)."""

    index: int
    kind: Kind
    app: str  # desktop-file id (best guess)
    pid: int | None = None  # host pid
    name: str = ""  # application.name, for display
    corked: bool = False
    source: str | None = None  # rec: name of the source it records (the mic)
    proc: str = ""  # which process: "pid:<n>", or "flatpak:<instance>" when the host pid is unknown

    @property
    def process(self) -> str | None:
        return self.proc or (f"pid:{self.pid}" if self.pid is not None else None)


def _unescape(unit: str) -> str:
    return re.sub(r"\\x([0-9a-fA-F]{2})", lambda m: chr(int(m.group(1), 16)), unit)


def app_from_cgroup(text: str) -> str | None:
    """Desktop-file id from /proc/<pid>/cgroup (systemd's ``app-<launcher>-<id>-<n>.scope``)."""
    for line in text.splitlines():
        path = line.rpartition(":")[2].strip()
        m = _OWN.search(path) or _SCOPE.search(path) or _SERVICE.search(path)
        if m:
            return _unescape(m.group("id"))
        snap = _SNAP.search(path)
        if snap:
            return f"{snap.group('snap')}_{snap.group('app')}"
    return None


def read_cgroup(pid: int) -> str:
    try:
        return Path(f"/proc/{pid}/cgroup").read_text(encoding="utf-8")
    except OSError:
        return ""


def app_id(pid: int | None, client: Mapping[str, str], stream: Mapping[str, str]) -> str:
    """Desktop-file id for a stream: scope > Flatpak portal id > binary > application.name."""
    if pid is not None:
        found = app_from_cgroup(read_cgroup(pid))
        if found:
            return found
    portal = client.get("pipewire.access.portal.app_id")
    if portal:
        return portal
    binary = client.get("application.process.binary") or stream.get("application.process.binary") or ""
    if binary:
        return BINARY_ALIASES.get(binary, binary)
    return client.get("application.name") or stream.get("application.name") or "unknown"


def _is_pulse_server(pid: int) -> bool:
    try:
        return Path(f"/proc/{pid}/comm").read_text(encoding="utf-8").strip() == "pipewire-pulse"
    except OSError:
        return False


def host_pid(client: Mapping[str, str], stream: Mapping[str, str]) -> int | None:
    sec = client.get("pipewire.sec.pid", "")
    if sec.isdigit() and not _is_pulse_server(int(sec)):
        return int(sec)  # a native PipeWire client: its host pid, Flatpak included
    sandboxed = client.get("pipewire.access") == "flatpak" or client.get("pipewire.sec.flatpak") == "true"
    own = client.get("application.process.id") or stream.get("application.process.id") or ""
    return int(own) if own.isdigit() and not sandboxed else None  # inside a sandbox it means nothing here


def process_key(pid: int | None, client: Mapping[str, str]) -> str:
    if pid is not None:
        return f"pid:{pid}"
    instance = client.get("pipewire.access.portal.instance_id") or client.get("pipewire.access.portal.app_id")
    return f"flatpak:{instance}" if instance else ""


def make_stream(
    kind: Kind,
    index: int,
    stream: Mapping[str, str],
    client: Mapping[str, str],
    *,
    corked: bool = False,
    source: str | None = None,
    own_pid: int | None = None,
) -> Stream | None:
    """Build a Stream from proplists, or None when it must be ignored."""
    name = client.get("application.name") or stream.get("application.name") or ""
    if name in IGNORED_NAMES or stream.get("media.name", "") in IGNORED_MEDIA:
        return None
    pid = host_pid(client, stream)
    if pid is not None and pid == (own_pid or os.getpid()):
        return None
    app = app_id(pid, client, stream)
    if app in IGNORED_APPS or app.lower() in IGNORED_APPS:
        return None
    return Stream(index, kind, app, pid, name or app, corked, source, process_key(pid, client))


class PulseWatcher:
    """Follows sink-inputs and source-outputs; reconnects when the sound server restarts."""

    RETRY = (1.0, 2.0, 5.0, 10.0)

    def __init__(
        self,
        on_add: Callable[[Stream], None],
        on_remove: Callable[[Kind, int], None],
        *,
        server: str | None = None,
    ) -> None:
        self.on_add = on_add
        self.on_remove = on_remove
        self.server = server
        self.connected = False
        self.error = ""
        self._known: set[tuple[Kind, int]] = set()

    async def run(self) -> None:
        attempt = 0
        while True:
            try:
                await self._session()
                attempt = 0
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # the sound server went away or never came
                self.error = f"{type(exc).__name__}: {exc}"
                # Once per outage: retrying every 10 s wrote 8,640 warnings a day without a sound server.
                first = attempt == 0 or self.connected
                log.log(logging.WARNING if first else logging.DEBUG, "sound server: %s", self.error)
            self.connected = False
            for kind, index in list(self._known):
                self._drop(kind, index)
            await asyncio.sleep(self.RETRY[min(attempt, len(self.RETRY) - 1)])
            attempt += 1

    async def _session(self) -> None:
        import pulsectl
        import pulsectl_asyncio

        async with pulsectl_asyncio.PulseAsync(f"{brand.AUDIO_CLIENT_NAME}-watch", server=self.server) as pulse:
            self.connected = True
            self.error = ""
            mask: Any = pulsectl.PulseEventMaskEnum  # an EnumValue table, not a real Enum
            events = pulse.subscribe_events(mask.sink_input, mask.source_output)
            for si in await pulse.sink_input_list():
                await self._add(pulse, "play", si)
            for so in await pulse.source_output_list():
                await self._add(pulse, "rec", so)
            async for ev in events:
                kind: Kind = "play" if ev.facility == "sink_input" else "rec"
                if ev.t == "remove":
                    self._drop(kind, ev.index)
                    continue
                with contextlib.suppress(Exception):  # gone between the event and the query
                    obj = await (
                        pulse.sink_input_info(ev.index) if kind == "play" else pulse.source_output_info(ev.index)
                    )
                    await self._add(pulse, kind, obj)

    async def _add(self, pulse: Any, kind: Kind, obj: Any) -> None:
        client: Mapping[str, str] = {}
        if obj.client is not None and obj.client != INVALID_INDEX:
            with contextlib.suppress(Exception):
                client = (await pulse.client_info(obj.client)).proplist
        source = None
        if kind == "rec" and obj.source != INVALID_INDEX:
            # A stream not linked yet has no source; a later "change" event fills it in.
            src = None
            with contextlib.suppress(Exception):
                src = await pulse.source_info(obj.source)
            if src is not None:
                if src.monitor_of_sink != INVALID_INDEX:
                    return  # recording the desktop's sound (OBS, parec): not a microphone
                source = src.name
        stream = make_stream(
            kind, obj.index, obj.proplist, client, corked=bool(getattr(obj, "corked", False)), source=source
        )
        if stream is None:
            return
        self._known.add((kind, obj.index))
        self.on_add(stream)

    def _drop(self, kind: Kind, index: int) -> None:
        if (kind, index) in self._known:
            self._known.discard((kind, index))
            self.on_remove(kind, index)
