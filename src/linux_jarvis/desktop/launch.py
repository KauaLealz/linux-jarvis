"""``open``: an app, site, file, folder or settings panel (C2; plan 1759-1760, 1962-1964).

Resolution has no side effects (policy sees the result first). Launching goes through
``systemd-run --user --scope``, so the app lives in its own unit outside the daemon's
service and survives a restart of it. Chrome, Chromium and Electron apps get
``--force-renderer-accessibility``: the only wake-up that worked (research note 8).
GLib-thread functions here use Gio; ``launch`` itself runs on the core loop.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import secrets
import shutil
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from linux_jarvis import brand, errors
from linux_jarvis.desktop.api import OpenTarget
from linux_jarvis.desktop.model import fold

log = logging.getLogger(__name__)

CHROMIUM_FLAG = "--force-renderer-accessibility"
#: Apps built on Chromium or Electron (desktop ids and executables).
# shortcut: a fixed list; evolve by detecting libchromium/electron in the executable.
CHROMIUM_LIKE = frozenset(
    {
        "google-chrome", "google-chrome-stable", "google-chrome-beta", "chromium", "chromium-browser",
        "chromium_chromium", "org.chromium.Chromium", "com.google.Chrome", "brave-browser", "com.brave.Browser",
        "microsoft-edge", "microsoft-edge-stable", "com.microsoft.Edge", "vivaldi-stable", "opera",
        "code", "code-insiders", "com.visualstudio.code", "code_code", "slack", "com.slack.Slack", "slack_slack",
        "discord", "com.discordapp.Discord", "signal-desktop", "org.signal.Signal", "obsidian",
        "md.obsidian.Obsidian", "spotify", "com.spotify.Client", "teams-for-linux", "cursor", "windsurf",
    }
)  # fmt: skip

SETTINGS_APP = "org.gnome.Settings"
_SETTINGS = re.compile(
    r"^(?:settings|configura[cç](?:[õo]es|[aã]o)|ajustes|preferences|prefer[eê]ncias)\b[\s:>›-]*(.*)$", re.I
)
#: Spoken panel names -> gnome-control-center panel ids.
PANELS = {
    "wifi": "wifi", "wi-fi": "wifi", "rede": "network", "network": "network", "bluetooth": "bluetooth",
    "tela": "display", "telas": "display", "monitor": "display", "display": "display", "displays": "display",
    "som": "sound", "audio": "sound", "sound": "sound", "energia": "power", "bateria": "power", "power": "power",
    "teclado": "keyboard", "keyboard": "keyboard", "mouse": "mouse", "touchpad": "mouse",
    "impressoras": "printers", "impressora": "printers", "printers": "printers", "privacidade": "privacy",
    "privacy": "privacy", "notificacoes": "notifications", "notifications": "notifications",
    "aparencia": "ubuntu", "appearance": "ubuntu", "fundo": "background", "background": "background",
    "usuarios": "system", "users": "system", "sistema": "system", "system": "system", "apps": "applications",
    "aplicativos": "applications", "applications": "applications", "acessibilidade": "universal-access",
    "accessibility": "universal-access", "multitarefa": "multitasking", "multitasking": "multitasking",
    "online accounts": "online-accounts", "contas online": "online-accounts", "compartilhamento": "sharing",
    "sharing": "sharing", "data e hora": "datetime", "date": "datetime", "regiao": "region", "idioma": "region",
    "region": "region", "language": "region", "cores": "color", "color": "color", "wacom": "wacom",
}  # fmt: skip
#: Link schemes open follows: web pages, and mailto (a draft in the mail app; nothing is sent).
OPEN_SCHEMES = frozenset({"http", "https", "mailto"})
_URL = re.compile(r"^[a-z][a-z0-9+.-]*://|^(?:mailto|tel):", re.I)
_DOMAIN = re.compile(r"^(?:www\.)?[\w-]+(?:\.[\w-]+)*\.[a-z]{2,}(?::\d+)?(?:[/?#].*)?$", re.I)


@dataclass(frozen=True)
class LaunchSpec:
    target: OpenTarget
    argv: tuple[str, ...]
    label: str


def _spec(target: OpenTarget, argv: tuple[str, ...], label: str) -> LaunchSpec:
    """The resolved target carries its command line (``OpenTarget.args``), so ``open``
    needs nothing kept from ``resolve``."""
    return LaunchSpec(replace(target, args=argv), argv, label)


def spec_of(target: OpenTarget) -> LaunchSpec:
    """Rebuild what ``resolve`` returned from the target alone. GLib thread."""
    if not target.args:
        raise errors.JarvisError("open was not resolved first", "Call open again.", code="internal")
    info = desktop_info(target.app) if target.app else None
    label = (info.get_display_name() if info is not None else "") or target.app or target.args[0]
    return LaunchSpec(target, target.args, label)


def app_info_class() -> Any:
    try:
        import gi  # type: ignore[import-not-found]

        gi.require_version("GioUnix", "2.0")
        from gi.repository import GioUnix  # type: ignore[import-not-found]

        return GioUnix.DesktopAppInfo
    except (ImportError, ValueError):
        from gi.repository import Gio  # type: ignore[import-not-found]

        return Gio.DesktopAppInfo


def desktop_info(desktop_id: str) -> Any:
    cls = app_info_class()
    try:
        return cls.new(desktop_id if desktop_id.endswith(".desktop") else f"{desktop_id}.desktop")
    except TypeError:
        return None


def app_id(info: Any) -> str:
    return (info.get_id() or "").removesuffix(".desktop")


def chromium_like(info: Any) -> bool:
    exe = os.path.basename(info.get_executable() or "")
    return app_id(info) in CHROMIUM_LIKE or exe in CHROMIUM_LIKE


def find_app(name: str) -> Any:
    """Installed app by id, name, executable or keyword (fuzzy). GLib thread."""
    from gi.repository import Gio  # type: ignore[import-not-found]
    from rapidfuzz import fuzz

    direct = desktop_info(name)
    if direct is not None:
        return direct
    needle = fold(name.strip())
    best: tuple[float, Any] = (0.0, None)
    for info in Gio.AppInfo.get_all():
        if not info.should_show():
            continue
        names = [
            info.get_display_name() or "",
            info.get_name() or "",
            app_id(info),
            os.path.basename(info.get_executable() or ""),
        ]
        keywords = [fold(k) for k in (info.get_keywords() if hasattr(info, "get_keywords") else []) or []]
        for n in names:
            if not n:
                continue
            folded = fold(n)
            if folded == needle:
                score = 100.0
            elif needle in folded.split() or folded.startswith(needle):
                score = 95.0
            else:
                score = fuzz.ratio(needle, folded)
            if score > best[0]:
                best = (score, info)
        if needle in keywords and best[0] < 90:
            best = (90.0, info)
    if best[0] < 85 or best[1] is None:
        raise errors.JarvisError(
            f"no installed app is called “{name}”",
            "Check the name with the user, or pass a website, file or folder.",
            code="no_app",
        )
    return best[1]


def _argv(info: Any, items: list[str]) -> list[str]:
    """Exec line with field codes expanded (Desktop Entry spec)."""
    from gi.repository import GLib  # type: ignore[import-not-found]

    ok, words = GLib.shell_parse_argv(info.get_commandline() or info.get_executable())
    if not ok:
        raise errors.JarvisError("the app's launcher is broken", "Open it from the GNOME menu instead.")
    out: list[str] = []
    used = False
    for w in words:
        if w in ("%u", "%f"):
            out += items[:1]
            used = True
        elif w in ("%U", "%F"):
            out += items
            used = True
        elif w in ("%i", "%c", "%k", "%d", "%D", "%n", "%N", "%v", "%m") or w.startswith("@@"):
            continue
        else:
            out.append(w.replace("%%", "%"))
    if items and not used:
        out += items
    if chromium_like(info) and CHROMIUM_FLAG not in out:
        out.append(CHROMIUM_FLAG)
    return out


def resolve(target: str, app: str | None) -> LaunchSpec:
    """What ``open(target, app)`` will do. GLib thread, no side effects."""
    from gi.repository import Gio  # type: ignore[import-not-found]

    text = target.strip()
    viewer = find_app(app) if app else None
    m = _SETTINGS.match(text)
    if m and not viewer:
        info = desktop_info(SETTINGS_APP)
        if info is None:
            raise errors.JarvisError("GNOME Settings is not installed", "Install gnome-control-center.")
        panel = PANELS.get(fold(m.group(1).strip()), "") if m.group(1).strip() else ""
        if m.group(1).strip() and not panel:
            raise errors.JarvisError(
                f"there is no settings panel called “{m.group(1).strip()}”",
                f"Use one of: {', '.join(sorted(set(PANELS.values())))}.",
                code="no_panel",
            )
        label = info.get_display_name() or "Settings"
        summary = f"{label} › {panel}" if panel else label
        return _spec(
            OpenTarget("app", SETTINGS_APP, summary=summary),
            ("gnome-control-center", *([panel] if panel else [])),
            label,
        )
    path = Path(text[7:] if text.startswith("file://") else text).expanduser()
    looks_like_path = text.startswith(("/", "~", "./", "../", "file://"))
    if looks_like_path or (not _URL.match(text) and path.exists() and not _DOMAIN.match(text)):
        if not path.exists():
            raise errors.JarvisError(
                f"nothing exists at {path}", "Check the path; run can search for the file.", code="no_file"
            )
        path = path.resolve()
        kind = "folder" if path.is_dir() else "file"
        if viewer is None:
            ctype = "inode/directory" if kind == "folder" else (Gio.content_type_guess(str(path), None)[0] or "")
            viewer = Gio.AppInfo.get_default_for_type(ctype, False)
            if viewer is None:
                raise errors.JarvisError(f"no app opens {path.name}", "Name an app to open it with.", code="no_app")
        label = viewer.get_display_name() or app_id(viewer)
        uri = Gio.File.new_for_path(str(path)).get_uri()
        items = [uri if viewer.supports_uris() else str(path)]
        return _spec(OpenTarget(kind, app_id(viewer), summary=f"{path} in {label}"), tuple(_argv(viewer, items)), label)
    if _URL.match(text) or _DOMAIN.match(text):
        url = text if _URL.match(text) else f"https://{text}"
        scheme = url.split(":", 1)[0].lower()
        if scheme not in OPEN_SCHEMES:
            # Other schemes (vscode://, apt://, steam://, tg://...) make another app act,
            # which is not "opening" (plan 1840-1841).
            raise errors.JarvisError(
                f"open does not follow {scheme}: links",
                "Open a web address (https), a mailto: link, an app, a file or a folder.",
                code="scheme",
            )
        if viewer is None:
            viewer = Gio.AppInfo.get_default_for_uri_scheme(scheme)
            if viewer is None:
                raise errors.JarvisError(f"no app opens {scheme} links", "Name an app to open it with.", code="no_app")
        host = urlsplit(url).hostname
        label = viewer.get_display_name() or app_id(viewer)
        return _spec(
            OpenTarget("url", app_id(viewer), site=host, summary=f"{url} in {label}"),
            tuple(_argv(viewer, [url])),
            label,
        )
    info = viewer or find_app(text)
    label = info.get_display_name() or app_id(info)
    return _spec(OpenTarget("app", app_id(info), summary=label), tuple(_argv(info, [])), label)


def unit_name(desktop_id: str) -> str:
    escaped = re.sub(r"[^A-Za-z0-9:_.]", lambda m: "".join(f"\\x{b:02x}" for b in m.group().encode()), desktop_id)
    return f"{brand.APP_UNIT_PREFIX}{escaped}-{secrets.token_hex(3)}"


_children: set[asyncio.Task[Any]] = set()


def _user_manager() -> bool:
    """The user's systemd manager is reachable from this session."""
    runtime = os.environ.get("XDG_RUNTIME_DIR", "")
    return bool(runtime) and os.path.exists(os.path.join(runtime, "systemd", "private"))


async def launch(spec: LaunchSpec) -> int:
    """Start the app in its own systemd scope. Returns the process id."""
    argv = list(spec.argv)
    if shutil.which("systemd-run") and _user_manager():
        unit = unit_name(spec.target.app or "app")
        argv = ["systemd-run", "--user", "--scope", "--quiet", "--collect", f"--unit={unit}", "--", *argv]
    else:
        # shortcut: without a user systemd the app stays in the daemon's cgroup (manual runs,
        # the isolated test session); evolve if a non-systemd install is ever supported.
        log.warning("no user systemd: launching %s directly", spec.target.app)
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError as exc:
        raise errors.JarvisError(
            f"could not start {spec.label}: {exc.strerror}", "Check that the app is installed."
        ) from exc
    task = asyncio.create_task(proc.wait())  # reap it when it exits
    _children.add(task)
    task.add_done_callback(_children.discard)
    return proc.pid
