"""The first analysis: what Ubuntu already knows about this PC (P1; plan 254-276, 1924-1950).

It reads the system, never the content, never opens an app and never calls Claude:

    apps with a window and their category    .desktop files through Gio.AppInfo
    pinned and most used apps                org.gnome.shell favorite-apps (read only) and
                                             ~/.local/share/gnome-shell/application_state
    Ubuntu, GNOME, Wayland/X11, CPU, memory  /etc/os-release, GNOME D-Bus, /proc, /sys
    language, keyboard, screens and scale    locale, GSettings, Mutter DisplayConfig (read only)
    default browser, terminal and editor     Gio defaults, xdg-terminals.list
    folders and projects                     XDG user dirs, a bounded walk for git repos
    Claude Code, login and MCPs              ``claude --version``, ~/.claude.json (names only)
    microphone and speakers                  ``pw-dump`` (PipeWire graph, read only)

Target: under 5 s (P1). Every collector catches its own failure and reports it in
``problems``; one missing piece never stops the rest.

``collect_gio`` must run on the GLib thread inside the daemon (``ctx.glib``); the CLI and
tests may run it on any thread. Owner: setup (K05).
"""

from __future__ import annotations

import concurrent.futures
import json
import os
import platform
import re
import shutil
import subprocess
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from linux_jarvis.setup import suggest

SCHEMA_VERSION = 1
TIME_BUDGET = 5.0  # seconds (P1)
CLAUDE_MIN_VERSION = (2, 1, 327)  # plan 2743-2745: CLAUDE_CODE_EXECUTABLE needs this or newer
PROJECT_ROOTS = ("dev", "projects", "Projects", "projetos", "Projetos", "code", "src", "workspace", "git", "repos")
PROJECT_DEPTH = 3
PROJECT_LIMIT = 200
PROJECT_SECONDS = 1.0

Facts = dict[str, Any]


def _home(env: Mapping[str, str]) -> Path:
    return Path(env.get("HOME") or Path.home())


def _run(cmd: list[str], timeout: float = 3.0) -> str:
    """stdout of a read-only command, "" when it is missing or fails."""
    if not shutil.which(cmd[0]) and not Path(cmd[0]).is_file():
        return ""
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError):
        return ""
    return out.stdout if out.returncode == 0 else ""


def parse_version(text: str) -> tuple[int, ...]:
    m = re.search(r"(\d+(?:\.\d+)+)", text or "")
    return tuple(int(x) for x in m.group(1).split(".")) if m else ()


# --------------------------------------------------------------------------- system


def read_os_release(path: Path = Path("/etc/os-release")) -> dict[str, str]:
    out: dict[str, str] = {}
    try:
        for line in path.read_text().splitlines():
            key, sep, value = line.partition("=")
            if sep:
                out[key.strip()] = value.strip().strip('"')
    except OSError:
        pass
    return out


def collect_os(env: Mapping[str, str]) -> Facts:
    rel = read_os_release()
    session = (env.get("XDG_SESSION_TYPE") or "").lower()
    if not session:
        session = "wayland" if env.get("WAYLAND_DISPLAY") else ("x11" if env.get("DISPLAY") else "")
    return {
        "os": rel.get("NAME", "Linux"),
        "os_id": rel.get("ID", ""),
        "os_version": rel.get("VERSION_ID", ""),
        "pretty": rel.get("PRETTY_NAME", ""),
        "kernel": platform.release(),
        "session": session,
        "desktop": env.get("XDG_CURRENT_DESKTOP", ""),
        "language": (env.get("LC_ALL") or env.get("LC_MESSAGES") or env.get("LANG") or "").split(".")[0],
    }


def collect_hardware(proc: Path = Path("/proc"), sys_drm: Path = Path("/sys/class/drm")) -> Facts:
    cpu = ""
    try:
        for line in (proc / "cpuinfo").read_text().splitlines():
            if line.startswith("model name"):
                cpu = re.sub(r"\s+", " ", line.split(":", 1)[1]).strip()
                break
    except OSError:
        pass
    ram_gb = 0.0
    try:
        for line in (proc / "meminfo").read_text().splitlines():
            if line.startswith("MemTotal:"):
                ram_gb = round(int(line.split()[1]) / 1024 / 1024, 1)
                break
    except (OSError, ValueError, IndexError):
        pass
    vendors = {"0x8086": "Intel", "0x10de": "NVIDIA", "0x1002": "AMD"}
    gpus: list[str] = []
    for card in sorted(sys_drm.glob("card[0-9]")):
        try:
            vendor = (card / "device" / "vendor").read_text().strip()
        except OSError:
            continue
        driver = ""
        with_driver = card / "device" / "driver"
        if with_driver.exists():
            driver = with_driver.resolve().name
        label = vendors.get(vendor, vendor) + (f" ({driver})" if driver else "")
        if label not in gpus:
            gpus.append(label)
    return {"cpu": cpu, "threads": os.cpu_count() or 0, "ram_gb": ram_gb, "gpus": gpus}


# --------------------------------------------------------------------------- GNOME (GLib thread)


def _settings(schema: str) -> Any:
    from gi.repository import Gio  # type: ignore[import-not-found]

    source = Gio.SettingsSchemaSource.get_default()
    if source is None or source.lookup(schema, True) is None:
        return None
    return Gio.Settings.new(schema)


def _dbus_call(bus: Any, dest: str, path: str, iface: str, method: str, args: Any = None) -> Any:
    from gi.repository import Gio  # type: ignore[import-not-found]

    return bus.call_sync(dest, path, iface, method, args, None, Gio.DBusCallFlags.NO_AUTO_START, 800, None)


def _screens(bus: Any) -> list[dict[str, Any]]:
    reply = _dbus_call(
        bus, "org.gnome.Mutter.DisplayConfig", "/org/gnome/Mutter/DisplayConfig",
        "org.gnome.Mutter.DisplayConfig", "GetCurrentState",
    ).unpack()  # fmt: skip
    _serial, monitors, logical, _props = reply
    sizes: dict[str, tuple[int, int]] = {}
    for spec, modes, _mprops in monitors:
        for mode in modes:
            if mode[6].get("is-current"):
                sizes[spec[0]] = (int(mode[1]), int(mode[2]))
    screens = []
    for _x, _y, scale, _transform, primary, specs, _lprops in logical:
        for spec in specs:
            w, h = sizes.get(spec[0], (0, 0))
            screens.append(
                {
                    "connector": spec[0],
                    "width": w,
                    "height": h,
                    "scale": round(float(scale), 2),
                    "primary": bool(primary),
                }
            )
    return screens


def collect_gio(problems: list[str] | None = None) -> Facts:
    """Apps, defaults, GSettings and GNOME D-Bus facts. Run on the GLib thread in the daemon."""
    problems = problems if problems is not None else []
    import gi  # type: ignore[import-not-found]

    gi.require_version("Gio", "2.0")
    from gi.repository import Gio, GLib  # type: ignore[import-not-found]

    out: Facts = {}
    apps = []
    for info in Gio.AppInfo.get_all():
        try:
            if not info.should_show():
                continue
            app_id = (info.get_id() or "").removesuffix(".desktop")
            if not app_id:
                continue
            cats = [c for c in (info.get_categories() or "").split(";") if c] if hasattr(info, "get_categories") else []
            in_terminal = hasattr(info, "get_boolean") and info.get_boolean("Terminal")
            if in_terminal or "ConsoleOnly" in cats:  # no window of its own: lives in a terminal
                continue
            exe = Path(info.get_executable() or "").name
            apps.append({"id": app_id, "name": info.get_name() or app_id, "categories": cats, "exe": exe})
        except Exception as exc:  # one broken .desktop file must not hide the others
            problems.append(f"app: {type(exc).__name__}")
    out["apps"] = apps

    shown = {a["id"] for a in apps}

    def default_for(kind: str, scheme: bool = False) -> str:
        try:
            app = (
                Gio.AppInfo.get_default_for_uri_scheme(kind)
                if scheme
                else Gio.AppInfo.get_default_for_type(kind, False)
            )
        except Exception:
            app = None
        if app is None:
            return ""
        app_id = (app.get_id() or "").removesuffix(".desktop")
        if app_id in shown:
            return app_id
        # A hidden user entry (e.g. "userapp-Firefox-XXXX" made by "Open with"): the visible
        # app with the same program or name is the one the user knows.
        exe, name = Path(app.get_executable() or "").name, (app.get_name() or "").lower()
        match = next((a["id"] for a in apps if exe and a["exe"] == exe), None)
        return match or next((a["id"] for a in apps if a["name"].lower() == name), app_id)

    out["browser"] = default_for("https", scheme=True)
    out["editor"] = default_for("text/plain")

    shell = _settings("org.gnome.shell")
    out["pinned"] = [a.removesuffix(".desktop") for a in shell.get_strv("favorite-apps")] if shell else []
    iface = _settings("org.gnome.desktop.interface")
    out["accessibility"] = bool(iface.get_boolean("toolkit-accessibility")) if iface else False
    out["text_scale"] = float(iface.get_double("text-scaling-factor")) if iface else 1.0
    sources = _settings("org.gnome.desktop.input-sources")
    keyboards: list[str] = []
    if sources:
        keyboards = [str(layout) for _kind, layout in sources.get_value("sources").unpack()]
    out["keyboard"] = keyboards
    term = _settings("org.gnome.desktop.default-applications.terminal")
    out["terminal_setting"] = term.get_string("exec") if term else ""

    dirs = {
        "desktop": GLib.UserDirectory.DIRECTORY_DESKTOP,
        "documents": GLib.UserDirectory.DIRECTORY_DOCUMENTS,
        "downloads": GLib.UserDirectory.DIRECTORY_DOWNLOAD,
        "music": GLib.UserDirectory.DIRECTORY_MUSIC,
        "pictures": GLib.UserDirectory.DIRECTORY_PICTURES,
        "videos": GLib.UserDirectory.DIRECTORY_VIDEOS,
    }
    out["folders"] = {k: d for k, v in dirs.items() if (d := GLib.get_user_special_dir(v))}

    out["gnome"] = ""
    out["screens"] = []
    try:
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    except Exception as exc:
        problems.append(f"session bus: {type(exc).__name__}")
        return out
    try:
        version = _dbus_call(
            bus, "org.gnome.Shell", "/org/gnome/Shell", "org.freedesktop.DBus.Properties", "Get",
            GLib.Variant("(ss)", ("org.gnome.Shell", "ShellVersion")),
        ).unpack()[0]  # fmt: skip
        out["gnome"] = str(version)
    except Exception as exc:
        problems.append(f"gnome version: {_short(exc)}")
    try:
        out["screens"] = _screens(bus)
    except Exception as exc:
        problems.append(f"screens: {_short(exc)}")
    return out


def _short(exc: BaseException) -> str:
    text = str(exc).splitlines()[0] if str(exc) else type(exc).__name__
    return text[:120]


def gnome_version_from_file(path: Path = Path("/usr/share/gnome/gnome-version.xml")) -> str:
    try:
        root = ET.parse(path).getroot()  # noqa: S314 - a local system file
    except (OSError, ET.ParseError):
        return ""
    parts = [root.findtext(k) or "" for k in ("platform", "minor")]
    return ".".join(p for p in parts if p)


# --------------------------------------------------------------------------- usage


def read_usage(path: Path) -> dict[str, dict[str, float]]:
    """GNOME Shell's own usage history: app id -> {score, last_seen (epoch s)}."""
    try:
        root = ET.parse(path).getroot()  # noqa: S314 - written by GNOME Shell, read only
    except (OSError, ET.ParseError):
        return {}
    usage: dict[str, dict[str, float]] = {}
    for el in root.iter("application"):
        app_id = (el.get("id") or "").removesuffix(".desktop")
        if not app_id:
            continue
        try:
            score = float(el.get("score") or 0)
            seen = float(el.get("last-seen") or 0)
        except ValueError:
            continue
        old = usage.get(app_id)
        usage[app_id] = {
            "score": score + (old["score"] if old else 0.0),
            "last_seen": max(seen, old["last_seen"] if old else 0.0),
        }
    return usage


def default_terminal(env: Mapping[str, str], app_ids: set[str], terminal_setting: str, terminals: list[str]) -> str:
    """xdg-terminal-exec lists (user, system, distro), then GNOME's setting, then the first terminal app."""
    home = _home(env)
    desktops = [d.lower() for d in (env.get("XDG_CURRENT_DESKTOP") or "").split(":") if d]
    config = Path(env.get("XDG_CONFIG_HOME") or home / ".config")
    dirs = [config, Path("/etc/xdg"), Path("/usr/share/xdg-terminal-exec")]
    for d in dirs:
        for name in [f"{x}-xdg-terminals.list" for x in desktops] + ["xdg-terminals.list"]:
            try:
                lines = (d / name).read_text().splitlines()
            except OSError:
                continue
            for line in lines:
                entry = line.strip().removesuffix(".desktop").split(":")[0]
                if entry and not entry.startswith("#") and entry in app_ids:
                    return entry
    if terminal_setting:
        for app in terminals:
            if terminal_setting.lower() in app.lower():
                return app
    return terminals[0] if terminals else ""


# --------------------------------------------------------------------------- Claude Code


def claude_config_dir(env: Mapping[str, str]) -> Path:
    custom = env.get("CLAUDE_CONFIG_DIR")
    return Path(custom) if custom else _home(env) / ".claude"


def claude_json_path(env: Mapping[str, str]) -> Path:
    custom = env.get("CLAUDE_CONFIG_DIR")
    return Path(custom) / ".claude.json" if custom else _home(env) / ".claude.json"


def mcp_names(config: Mapping[str, Any]) -> list[str]:
    """MCP server names from ~/.claude.json: user scope and each project. Names only, never values."""
    names: set[str] = set()
    top = config.get("mcpServers")
    if isinstance(top, dict):
        names.update(str(k) for k in top)
    projects = config.get("projects")
    if isinstance(projects, dict):
        for project in projects.values():
            servers = project.get("mcpServers") if isinstance(project, dict) else None
            if isinstance(servers, dict):
                names.update(str(k) for k in servers)
    return sorted(names)


def collect_claude(env: Mapping[str, str]) -> Facts:
    home = _home(env)
    path = shutil.which("claude", path=env.get("PATH")) or ""
    if not path and (home / ".local/bin/claude").exists():
        path = str(home / ".local/bin/claude")
    version = parse_version(_run([path, "--version"])) if path else ()
    config: dict[str, Any] = {}
    try:
        loaded = json.loads(claude_json_path(env).read_text())
        config = loaded if isinstance(loaded, dict) else {}
    except (OSError, ValueError):
        pass
    credentials = (claude_config_dir(env) / ".credentials.json").exists()
    return {
        "installed": bool(path),
        "path": path,
        "version": ".".join(map(str, version)),
        "version_ok": bool(version) and version >= CLAUDE_MIN_VERSION,
        # Presence of the account key or the credentials file; the values are never read out.
        "logged_in": credentials or isinstance(config.get("oauthAccount"), dict),
        "mcps": mcp_names(config),
    }


# --------------------------------------------------------------------------- PipeWire


def parse_pw_dump(objects: list[dict[str, Any]]) -> Facts:
    defaults: dict[str, str] = {}
    mics: list[dict[str, Any]] = []
    outputs: list[dict[str, Any]] = []
    for obj in objects:
        if (
            obj.get("type") == "PipeWire:Interface:Metadata"
            and (obj.get("props") or {}).get("metadata.name") == "default"
        ):
            for item in obj.get("metadata") or []:
                value = item.get("value")
                if item.get("key") in ("default.audio.sink", "default.audio.source") and isinstance(value, dict):
                    defaults[item["key"]] = str(value.get("name", ""))
    for obj in objects:
        if obj.get("type") != "PipeWire:Interface:Node":
            continue
        props = (obj.get("info") or {}).get("props") or {}
        klass = props.get("media.class")
        if klass not in ("Audio/Source", "Audio/Sink"):
            continue
        node = {
            "name": str(props.get("node.description") or props.get("node.nick") or props.get("node.name") or ""),
            "node": str(props.get("node.name") or ""),
            "bluetooth": str(props.get("device.api") or props.get("api.bluez5.profile") or "").startswith("bluez"),
        }
        (mics if klass == "Audio/Source" else outputs).append(node)
    for nodes, key in ((mics, "default.audio.source"), (outputs, "default.audio.sink")):
        for node in nodes:
            node["default"] = node["node"] == defaults.get(key)
    return {
        "microphones": mics,
        "outputs": outputs,
        "default_microphone": next((n["name"] for n in mics if n["default"]), mics[0]["name"] if mics else ""),
        "default_output": next((n["name"] for n in outputs if n["default"]), outputs[0]["name"] if outputs else ""),
    }


def collect_audio() -> Facts:
    raw = _run(["pw-dump"], timeout=3.0)
    if not raw:
        return {"microphones": [], "outputs": [], "default_microphone": "", "default_output": "", "available": False}
    try:
        data = json.loads(raw)
    except ValueError:
        return {"microphones": [], "outputs": [], "default_microphone": "", "default_output": "", "available": False}
    return {**parse_pw_dump(data if isinstance(data, list) else []), "available": True}


# --------------------------------------------------------------------------- projects


def find_projects(roots: list[Path], *, depth: int = PROJECT_DEPTH, limit: int = PROJECT_LIMIT) -> list[str]:
    """Folders with a .git inside ``roots`` (bounded in depth, count and time)."""
    found: list[str] = []
    deadline = time.monotonic() + PROJECT_SECONDS
    seen: set[Path] = set()
    for root in roots:
        stack = [(root, 0)]
        while stack and len(found) < limit and time.monotonic() < deadline:
            folder, level = stack.pop()
            try:
                real = folder.resolve()
            except OSError:
                continue
            if real in seen:
                continue
            seen.add(real)
            if (folder / ".git").exists():
                found.append(str(folder))
                continue
            if level >= depth:
                continue
            try:
                children = sorted(p for p in folder.iterdir() if p.is_dir() and not p.name.startswith("."))
            except OSError:
                continue
            stack.extend((c, level + 1) for c in reversed(children) if c.name not in ("node_modules", ".venv"))
    return found


# --------------------------------------------------------------------------- whole


def build_apps(
    raw: list[dict[str, Any]], pinned: list[str], usage: Mapping[str, Mapping[str, float]]
) -> list[dict[str, Any]]:
    apps = []
    for app in raw:
        perm, why = suggest.suggest(app["id"], app["name"], app.get("categories", []))
        use = usage.get(app["id"], {})
        apps.append(
            {
                **app,
                "suggestion": perm.value,
                "why": why,
                "pinned": app["id"] in pinned,
                "score": float(use.get("score", 0.0)),
                "last_seen": float(use.get("last_seen", 0.0)),
            }
        )
    apps.sort(key=lambda a: (not a["pinned"], -a["score"], a["name"].lower()))
    return apps


def fingerprint(os_release: Path = Path("/etc/os-release"), shell: Path = Path("/usr/bin/gnome-shell")) -> str:
    """Changes after an Ubuntu update: the release, the kernel or the GNOME Shell binary.
    Cheap (no D-Bus), so the daemon can compare it at every start."""
    try:
        shell_mtime = str(int(shell.stat().st_mtime))
    except OSError:
        shell_mtime = ""
    return "|".join((read_os_release(os_release).get("VERSION_ID", ""), platform.release(), shell_mtime))


def analyze(
    env: Mapping[str, str] | None = None,
    *,
    run_gio: Callable[[Callable[[], Facts]], Facts] | None = None,
    gio: Callable[[list[str]], Facts] | None = None,
) -> Facts:
    """Run every collector (in parallel) and return the analysis as plain JSON data.

    ``run_gio(fn)`` runs ``fn`` where GLib work is allowed (the daemon passes its GLib
    thread); by default it runs on a worker thread. ``gio`` replaces ``collect_gio``
    (tests without a GNOME session).
    """
    env = dict(os.environ if env is None else env)
    started = time.monotonic()
    problems: list[str] = []
    gio_fn = gio or collect_gio
    home = _home(env)

    def gio_part() -> Facts:
        try:
            return gio_fn(problems)
        except Exception as exc:
            problems.append(f"gnome: {_short(exc)}")
            return {}

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        f_gio = pool.submit(run_gio, gio_part) if run_gio else pool.submit(gio_part)
        f_os = pool.submit(collect_os, env)
        f_hw = pool.submit(collect_hardware)
        f_claude = pool.submit(collect_claude, env)
        f_audio = pool.submit(collect_audio)
        data_home = Path(env.get("XDG_DATA_HOME") or home / ".local/share")
        f_usage = pool.submit(read_usage, data_home / "gnome-shell" / "application_state")
        g = _result(f_gio, problems, "gnome")
        documents = (g.get("folders") or {}).get("documents")
        roots = [home / r for r in PROJECT_ROOTS] + ([Path(documents)] if documents else [])
        f_projects = pool.submit(find_projects, [r for r in roots if r.is_dir()])
        system = {**_result(f_os, problems, "os"), **_result(f_hw, problems, "hardware")}
        claude = _result(f_claude, problems, "claude")
        audio = _result(f_audio, problems, "audio")
        usage = _result(f_usage, problems, "usage")
        projects = _result(f_projects, problems, "projects") or []

    if not audio.get("available"):
        problems.append("audio: pw-dump gave nothing (is PipeWire running?)")
    system.update(
        gnome=g.get("gnome") or gnome_version_from_file(),
        keyboard=g.get("keyboard", []),
        screens=g.get("screens", []),
        text_scale=g.get("text_scale", 1.0),
        accessibility=g.get("accessibility", False),
    )
    raw_apps = g.get("apps", [])
    ids = {a["id"] for a in raw_apps}
    terminals = [a["id"] for a in raw_apps if "TerminalEmulator" in a.get("categories", [])]
    apps = build_apps(raw_apps, g.get("pinned", []), usage)
    most_used = [a["id"] for a in sorted(apps, key=lambda a: -a["score"]) if a["score"] > 0][:10]
    return {
        "version": SCHEMA_VERSION,
        "at": time.time(),
        "seconds": round(time.monotonic() - started, 3),
        "fingerprint": fingerprint(),
        "system": system,
        "defaults": {
            "browser": g.get("browser", ""),
            "editor": g.get("editor", ""),
            "terminal": default_terminal(env, ids, g.get("terminal_setting", ""), terminals),
        },
        "folders": g.get("folders", {}),
        "projects": projects[:50],
        "projects_count": len(projects),
        "claude": claude,
        "audio": audio,
        "apps": apps,
        "pinned": [p for p in g.get("pinned", []) if p in ids],
        "most_used": most_used,
        "problems": problems,
    }


def _result(fut: concurrent.futures.Future[Any], problems: list[str], name: str) -> Any:
    try:
        return fut.result(timeout=TIME_BUDGET)
    except Exception as exc:
        problems.append(f"{name}: {_short(exc)}")
        return {}


# --------------------------------------------------------------------------- summary


def groups(apps: list[dict[str, Any]], key: str = "suggestion") -> dict[str, list[str]]:
    """permission -> app names, in display order (pinned and most used first)."""
    out: dict[str, list[str]] = {"allowed": [], "on_request": [], "blocked": []}
    for app in apps:
        out.setdefault(str(app.get(key)), []).append(str(app["name"]))
    return out


def voice_name(voice_id: str) -> str:
    """'pt-BR-AntonioNeural' -> 'Antonio'."""
    last = voice_id.rsplit("-", 1)[-1]
    return last.removesuffix("Neural") or voice_id
