"""System checks for ``jarvis doctor`` and the ``--report`` file (plan 541-549, 2646-2680, 2816).

The daemon gathers every subsystem's ``doctor_check()``; these are the setup ones: the
pieces the installer puts in place (Ubuntu and GNOME, app reading, Window Calls, system
packages, the read-only box, Claude Code, the ACP adapter, models, start at login,
keyboard shortcuts). Three of them have a fix the user can accept on the spot.

``write_report`` writes a file without personal data. Free text from other modules never
goes in: log lines keep only time, level, logger and the exception type; other subsystems'
errors and check details are left out (only setup's own details stay). What is left is
scrubbed: user name, host name, home path, e-mail addresses, long tokens, IP addresses and
the names the analysis knows (apps, MCP servers, projects).

Every probe goes through ``Probe`` so tests replace the system. Owner: setup (K28).
"""

from __future__ import annotations

import ast
import getpass
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from linux_jarvis import brand, i18n
from linux_jarvis.audio import models
from linux_jarvis.i18n import t
from linux_jarvis.paths import Paths
from linux_jarvis.setup import analysis
from linux_jarvis.subsystem import DoctorCheck

WINDOW_CALLS_UUID = "window-calls@domandoman.xyz"
ACP_VERSION = "0.120.1"
APPINDICATOR_TYPELIB = "AyatanaAppIndicator3-0.1.typelib"
KEYBINDING_PATHS = (
    "/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/jarvis-talk/",
    "/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/jarvis-stop/",
)
#: Files the installer puts into ``paths.models_dir`` (step 8), in voice's layout
#: (audio/models.py), checked only for being there (the installer checks the hashes).
MODEL_FILES = tuple(f.path for f in models.FILES if f.required)
PACKAGES = {"tmux": "tmux", "bwrap": "bubblewrap", "parec": "pulseaudio-utils"}

i18n.register(
    "setup.doctor",
    {
        "en": {
            "doctor.system": "Ubuntu, GNOME and Wayland",
            "doctor.system.bad": "Found {found}. {name} needs Ubuntu 24.04 or newer with GNOME on Wayland.",
            "doctor.system.fix": "Use Ubuntu 24.04 or newer and pick “Ubuntu” (Wayland) on the login screen.",
            "doctor.a11y": "App reading (accessibility)",
            "doctor.a11y.bad": "App reading is off, so {name} cannot read or use apps.",
            "doctor.a11y.fix": "Turn it on now? Then reopen your browser.",
            "doctor.wc": "Window Calls extension",
            "doctor.wc.missing": "Window Calls is not installed. Without it, {name} cannot switch windows.",
            "doctor.wc.missing.fix": "Run the installer again: packaging/install.sh",
            "doctor.wc.off": "Window Calls is off. Without it, {name} cannot switch windows.",
            "doctor.wc.off.fix": "Turn it on now? (On Wayland it starts at your next login.)",
            "doctor.wc.next_login": "Window Calls is on, and GNOME starts it at your next login.",
            "doctor.wc.next_login.fix": "Log out and back in.",
            "doctor.wc.gnome": "Window Calls does not support GNOME {gnome} yet; reading and direct actions still work.",  # noqa: E501
            "doctor.wc.gnome.fix": "Wait for a Window Calls update: gnome-extensions info {uuid}",
            "doctor.tray": "Tray icon library",
            "doctor.tray.bad": "The AppIndicator library is missing, so the tray icon cannot show.",
            "doctor.tray.fix": "Install it: sudo apt install gir1.2-ayatanaappindicator3-0.1",
            "doctor.packages": "System programs (tmux, bubblewrap, parec)",
            "doctor.packages.bad": "Missing: {missing}.",
            "doctor.packages.fix": "Install them: sudo apt install {packages}",
            "doctor.box": "Read-only box for commands",
            "doctor.box.bad": "bubblewrap cannot create its box: {detail}",
            "doctor.box.fix": "On Ubuntu 24.04, run the installer again (step 3 adds the AppArmor profile): packaging/install.sh",  # noqa: E501
            "doctor.claude": "Claude Code {version}",
            "doctor.claude.missing": "Claude Code was not found.",
            "doctor.claude.missing.fix": "Install it: curl -fsSL https://claude.ai/install.sh | bash",
            "doctor.claude.old": "Claude Code {version} is older than {minimum}.",
            "doctor.claude.old.fix": "Update it: claude update",
            "doctor.claude.login": "Claude Code is not signed in to your account.",
            "doctor.claude.login.fix": "Sign in: claude auth login",
            "doctor.acp": "Claude connection (ACP adapter {version})",
            "doctor.acp.bad": "The ACP adapter is missing or not version {version}: {detail}",
            "doctor.acp.fix": "Run the installer again (step 5): packaging/install.sh",
            "doctor.models": "Voice models",
            "doctor.models.bad": "Missing model files: {missing}.",
            "doctor.models.fix": "Run the installer again (step 8 downloads and checks them): packaging/install.sh",
            "doctor.login": "Start at login",
            "doctor.login.manual": "Manual run ({var} is set): the service is not used.",
            "doctor.login.missing": "The service is not installed, so {name} does not start at login.",
            "doctor.login.missing.fix": "Run the installer: packaging/install.sh",
            "doctor.login.off": "The service is installed but does not start at login.",
            "doctor.login.off.fix": "Turn it on now?",
            "doctor.keys": "Keyboard shortcuts (Super+J, Super+Shift+J)",
            "doctor.keys.bad": "The two shortcuts are not set, so Super+J and Super+Shift+J do nothing.",
            "doctor.keys.fix": "Run the installer again (step 7): packaging/install.sh",
            "doctor.fixed": "Fixed.",
            "doctor.fix_failed": "The fix did not work: {detail}",
            "doctor.no_fix": "There is no automatic fix for this one.",
        },
        "pt": {
            "doctor.system": "Ubuntu, GNOME e Wayland",
            "doctor.system.bad": "Encontrei {found}. O {name} precisa do Ubuntu 24.04 ou mais novo, com GNOME no Wayland.",  # noqa: E501
            "doctor.system.fix": "Use o Ubuntu 24.04 ou mais novo e escolha “Ubuntu” (Wayland) na tela de entrada.",
            "doctor.a11y": "Leitura de apps (acessibilidade)",
            "doctor.a11y.bad": "A leitura de apps está desligada, então o {name} não lê nem usa os apps.",
            "doctor.a11y.fix": "Ligar agora? Depois, reabra o navegador.",
            "doctor.wc": "Extensão Window Calls",
            "doctor.wc.missing": "A Window Calls não está instalada. Sem ela, o {name} não troca de janela.",
            "doctor.wc.missing.fix": "Rode o instalador de novo: packaging/install.sh",
            "doctor.wc.off": "A Window Calls está desligada. Sem ela, o {name} não troca de janela.",
            "doctor.wc.off.fix": "Ligar agora? (No Wayland, ela começa no próximo login.)",
            "doctor.wc.next_login": "A Window Calls está ligada, e o GNOME a inicia no próximo login.",
            "doctor.wc.next_login.fix": "Saia da sessão e entre de novo.",
            "doctor.wc.gnome": "A Window Calls ainda não aceita o GNOME {gnome}; leitura e ação direta continuam.",
            "doctor.wc.gnome.fix": "Espere uma atualização da Window Calls: gnome-extensions info {uuid}",
            "doctor.tray": "Biblioteca do ícone na barra",
            "doctor.tray.bad": "Falta a biblioteca AppIndicator, então o ícone na barra não aparece.",
            "doctor.tray.fix": "Instale: sudo apt install gir1.2-ayatanaappindicator3-0.1",
            "doctor.packages": "Programas do sistema (tmux, bubblewrap, parec)",
            "doctor.packages.bad": "Faltam: {missing}.",
            "doctor.packages.fix": "Instale: sudo apt install {packages}",
            "doctor.box": "Caixa de leitura dos comandos",
            "doctor.box.bad": "O bubblewrap não consegue criar a caixa: {detail}",
            "doctor.box.fix": "No Ubuntu 24.04, rode o instalador de novo (o passo 3 adiciona o perfil do AppArmor): packaging/install.sh",  # noqa: E501
            "doctor.claude": "Claude Code {version}",
            "doctor.claude.missing": "Não encontrei o Claude Code.",
            "doctor.claude.missing.fix": "Instale: curl -fsSL https://claude.ai/install.sh | bash",
            "doctor.claude.old": "O Claude Code {version} é mais antigo que o {minimum}.",
            "doctor.claude.old.fix": "Atualize: claude update",
            "doctor.claude.login": "O Claude Code saiu da sua conta.",
            "doctor.claude.login.fix": "Para voltar: claude auth login",
            "doctor.acp": "Ligação com o Claude (adaptador do ACP {version})",
            "doctor.acp.bad": "O adaptador do ACP falta ou não é a versão {version}: {detail}",
            "doctor.acp.fix": "Rode o instalador de novo (passo 5): packaging/install.sh",
            "doctor.models": "Modelos de voz",
            "doctor.models.bad": "Faltam arquivos de modelo: {missing}.",
            "doctor.models.fix": "Rode o instalador de novo (o passo 8 baixa e confere): packaging/install.sh",
            "doctor.login": "Ligar no login",
            "doctor.login.manual": "Execução manual ({var} definido): o serviço não é usado.",
            "doctor.login.missing": "O serviço não está instalado, então o {name} não liga no login.",
            "doctor.login.missing.fix": "Rode o instalador: packaging/install.sh",
            "doctor.login.off": "O serviço está instalado, mas não liga no login.",
            "doctor.login.off.fix": "Ligar agora?",
            "doctor.keys": "Atalhos do teclado (Super+J, Super+Shift+J)",
            "doctor.keys.bad": "Os dois atalhos não estão criados, então Super+J e Super+Shift+J não fazem nada.",
            "doctor.keys.fix": "Rode o instalador de novo (passo 7): packaging/install.sh",
            "doctor.fixed": "Consertado.",
            "doctor.fix_failed": "O conserto não funcionou: {detail}",
            "doctor.no_fix": "Este não tem conserto automático.",
        },
    },
)


@dataclass
class Probe:
    """Everything the checks read from the system. Tests pass a fake."""

    env: Mapping[str, str] = field(default_factory=lambda: dict(os.environ))

    def run(self, cmd: Sequence[str], timeout: float = 3.0) -> tuple[int, str]:
        if not shutil.which(cmd[0]) and not Path(cmd[0]).is_file():
            return 127, f"{cmd[0]}: not found"
        try:
            out = subprocess.run(list(cmd), capture_output=True, text=True, timeout=timeout, check=False)
        except subprocess.TimeoutExpired:
            return 124, "timed out"
        except OSError as exc:
            return 126, str(exc)
        return out.returncode, (out.stdout + out.stderr).strip()

    def which(self, name: str) -> bool:
        return shutil.which(name, path=self.env.get("PATH")) is not None

    def exists(self, path: Path) -> bool:
        return path.exists()

    def read(self, path: Path) -> str:
        try:
            return path.read_text()
        except OSError:
            return ""

    def facts(self) -> dict[str, Any]:
        return {**analysis.collect_os(self.env), "claude": analysis.collect_claude(self.env)}

    def gsetting(self, schema: str, key: str) -> str:
        rc, out = self.run(["gsettings", "get", schema, key])
        return out if rc == 0 else ""


def _home(probe: Probe) -> Path:
    return Path(probe.env.get("HOME") or Path.home())


def _data_home(probe: Probe) -> Path:
    return Path(probe.env.get("XDG_DATA_HOME") or _home(probe) / ".local/share")


def _config_home(probe: Probe) -> Path:
    return Path(probe.env.get("XDG_CONFIG_HOME") or _home(probe) / ".config")


# --------------------------------------------------------------------------- checks


@dataclass
class Check:
    key: str  # stable id used by fix()
    result: DoctorCheck


def _ok(key: str, name: str, detail: str = "") -> Check:
    return Check(key, DoctorCheck(name, True, detail))


def _bad(key: str, name: str, detail: str, fix: str, fixable: bool = False) -> Check:
    return Check(key, DoctorCheck(name, False, detail, fix, fixable))


def check_system(probe: Probe, facts: Mapping[str, Any]) -> Check:
    name = t("doctor.system")
    version = analysis.parse_version(str(facts.get("os_version", "")))
    good = (
        facts.get("os_id") == "ubuntu"
        and version >= (24, 4)
        and "gnome" in str(facts.get("desktop", "")).lower()
        and facts.get("session") == "wayland"
    )
    found = f"{facts.get('pretty') or facts.get('os')}, {facts.get('desktop') or '?'}, {facts.get('session') or '?'}"
    if good:
        return _ok("system", name, found)
    return _bad("system", name, t("doctor.system.bad", found=found), t("doctor.system.fix"))


def check_accessibility(probe: Probe) -> Check:
    name = t("doctor.a11y")
    if probe.gsetting("org.gnome.desktop.interface", "toolkit-accessibility") == "true":
        return _ok("a11y", name)
    return _bad("a11y", name, t("doctor.a11y.bad"), t("doctor.a11y.fix"), fixable=True)


def enabled_extensions(probe: Probe) -> list[str]:
    raw = probe.gsetting("org.gnome.shell", "enabled-extensions").replace("@as ", "").strip()
    try:
        value = ast.literal_eval(raw) if raw else []
    except (ValueError, SyntaxError):
        return []
    return [str(x) for x in value] if isinstance(value, list) else []


def window_calls_metadata(probe: Probe) -> dict[str, Any]:
    for base in (_data_home(probe), Path("/usr/share")):
        text = probe.read(base / "gnome-shell/extensions" / WINDOW_CALLS_UUID / "metadata.json")
        if text:
            try:
                data = json.loads(text)
                return data if isinstance(data, dict) else {}
            except ValueError:
                return {}
    return {}


def check_window_calls(probe: Probe, gnome: str) -> Check:
    name = t("doctor.wc")
    rc, out = probe.run(["gnome-extensions", "info", WINDOW_CALLS_UUID])
    meta = window_calls_metadata(probe)
    if rc != 0 and not meta:
        return _bad("window_calls", name, t("doctor.wc.missing"), t("doctor.wc.missing.fix"))
    major = gnome.split(".")[0] if gnome else ""
    supported = [str(v).split(".")[0] for v in meta.get("shell-version", [])]
    if major and supported and major not in supported:
        return _bad(
            "window_calls", name, t("doctor.wc.gnome", gnome=major), t("doctor.wc.gnome.fix", uuid=WINDOW_CALLS_UUID)
        )
    state = out.lower()
    if rc == 0 and ("state: active" in state or "enabled: yes" in state):
        return _ok("window_calls", name, f"v{meta.get('version', '?')}")
    if WINDOW_CALLS_UUID in enabled_extensions(probe):  # installed and turned on, not loaded yet
        return _bad("window_calls", name, t("doctor.wc.next_login"), t("doctor.wc.next_login.fix"))
    return _bad("window_calls", name, t("doctor.wc.off"), t("doctor.wc.off.fix"), fixable=True)


def check_tray_library(probe: Probe) -> Check:
    name = t("doctor.tray")
    dirs = [Path(f"/usr/lib/{platform.machine()}-linux-gnu/girepository-1.0"), Path("/usr/lib/girepository-1.0")]
    if any(probe.exists(d / APPINDICATOR_TYPELIB) for d in dirs):
        return _ok("tray", name)
    return _bad("tray", name, t("doctor.tray.bad"), t("doctor.tray.fix"))


def check_packages(probe: Probe) -> Check:
    name = t("doctor.packages")
    missing = [cmd for cmd in PACKAGES if not probe.which(cmd)]
    if not missing:
        return _ok("packages", name)
    return _bad(
        "packages",
        name,
        t("doctor.packages.bad", missing=", ".join(missing)),
        t("doctor.packages.fix", packages=" ".join(PACKAGES[m] for m in missing)),
    )


def check_box(probe: Probe) -> Check:
    """Run ``true`` inside an empty bubblewrap box: the real test of user namespaces + AppArmor."""
    name = t("doctor.box")
    if not probe.which("bwrap"):
        return _bad(
            "box", name, t("doctor.box.bad", detail="bwrap not found"), t("doctor.packages.fix", packages="bubblewrap")
        )
    rc, out = probe.run(
        ["bwrap", "--ro-bind", "/usr", "/usr", "--symlink", "usr/bin", "/bin", "--symlink", "usr/lib", "/lib",
         "--symlink", "usr/lib64", "/lib64", "--unshare-all", "--die-with-parent", "/usr/bin/true"],
        timeout=5.0,
    )  # fmt: skip
    if rc == 0:
        return _ok("box", name)
    return _bad("box", name, t("doctor.box.bad", detail=(out.splitlines() or ["?"])[-1][:160]), t("doctor.box.fix"))


def check_claude(facts: Mapping[str, Any]) -> Check:
    claude = facts.get("claude") or {}
    version = str(claude.get("version") or "?")
    name = t("doctor.claude", version=version if claude.get("installed") else "").strip()
    minimum = ".".join(map(str, analysis.CLAUDE_MIN_VERSION))
    if not claude.get("installed"):
        return _bad("claude", name, t("doctor.claude.missing"), t("doctor.claude.missing.fix"))
    if not claude.get("version_ok"):
        return _bad(
            "claude", name, t("doctor.claude.old", version=version, minimum=minimum), t("doctor.claude.old.fix")
        )
    if not claude.get("logged_in"):
        return _bad("claude", name, t("doctor.claude.login"), t("doctor.claude.login.fix"))
    return _ok("claude", name)


def acp_binary(paths: Paths) -> Path:
    """Where the installer puts the ACP adapter (step 5); core launches it from here."""
    return paths.data_dir / "acp" / "claude-agent-acp"


def check_acp(probe: Probe, paths: Paths) -> Check:
    name = t("doctor.acp", version=ACP_VERSION)
    binary = acp_binary(paths)
    if not probe.exists(binary):
        return _bad("acp", name, t("doctor.acp.bad", version=ACP_VERSION, detail=str(binary)), t("doctor.acp.fix"))
    rc, out = probe.run([str(binary), "--version"], timeout=5.0)
    if rc == 0 and out.strip() == ACP_VERSION:
        return _ok("acp", name)
    return _bad(
        "acp", name, t("doctor.acp.bad", version=ACP_VERSION, detail=out[:80] or f"exit {rc}"), t("doctor.acp.fix")
    )


def check_models(probe: Probe, paths: Paths) -> Check:
    name = t("doctor.models")
    missing = [f.split("/")[0] for f in MODEL_FILES if not probe.exists(paths.models_dir / f)]
    missing = list(dict.fromkeys(missing))
    if not missing:
        return _ok("models", name)
    return _bad("models", name, t("doctor.models.bad", missing=", ".join(missing)), t("doctor.models.fix"))


def unit_file(probe: Probe) -> Path:
    return _config_home(probe) / "systemd/user" / brand.SERVICE_UNIT


def check_login(probe: Probe) -> Check:
    name = t("doctor.login")
    if probe.env.get(brand.env("HOME")):
        return _ok("login", name, t("doctor.login.manual", var=brand.env("HOME")))
    if not probe.exists(unit_file(probe)):
        return _bad("login", name, t("doctor.login.missing"), t("doctor.login.missing.fix"))
    _, out = probe.run(["systemctl", "--user", "is-enabled", brand.SERVICE_UNIT])
    if out.strip() == "enabled":
        return _ok("login", name)
    return _bad("login", name, t("doctor.login.off"), t("doctor.login.off.fix"), fixable=True)


def check_keys(probe: Probe) -> Check:
    name = t("doctor.keys")
    value = probe.gsetting("org.gnome.settings-daemon.plugins.media-keys", "custom-keybindings")
    if all(p in value for p in KEYBINDING_PATHS):
        return _ok("keys", name)
    return _bad("keys", name, t("doctor.keys.bad"), t("doctor.keys.fix"))


def run_checks(paths: Paths, probe: Probe | None = None, facts: Mapping[str, Any] | None = None) -> list[Check]:
    probe = probe or Probe()
    facts = dict(facts) if facts is not None else probe.facts()
    gnome = str(facts.get("gnome") or analysis.gnome_version_from_file())
    return [
        check_system(probe, facts),
        check_accessibility(probe),
        check_window_calls(probe, gnome),
        check_tray_library(probe),
        check_packages(probe),
        check_box(probe),
        check_claude(facts),
        check_acp(probe, paths),
        check_models(probe, paths),
        check_login(probe),
        check_keys(probe),
    ]


#: key -> the command that repairs it (only after the user said yes in ``jarvis doctor``).
FIXES: dict[str, tuple[str, ...]] = {
    "a11y": ("gsettings", "set", "org.gnome.desktop.interface", "toolkit-accessibility", "true"),
    "login": ("systemctl", "--user", "enable", brand.SERVICE_UNIT),
}


def _enable_window_calls(probe: Probe) -> tuple[str, ...] | None:
    """The setting install.sh step 6 changes: ``gnome-extensions enable`` fails on Wayland
    until the shell loads a new extension at the next login, the setting does not. None when
    the current list cannot be read (writing then would drop the user's other extensions)."""
    if not probe.gsetting("org.gnome.shell", "enabled-extensions"):
        return None
    enabled = [e for e in enabled_extensions(probe) if e != WINDOW_CALLS_UUID]
    return ("gsettings", "set", "org.gnome.shell", "enabled-extensions", repr([*enabled, WINDOW_CALLS_UUID]))


def fix(key: str, name: str, probe: Probe | None = None) -> DoctorCheck:
    probe = probe or Probe()
    if key == "window_calls":
        wc = _enable_window_calls(probe)
        rc, out = probe.run(list(wc), timeout=10.0) if wc else (1, "cannot read org.gnome.shell enabled-extensions")
        if rc == 0:
            return DoctorCheck(name, True, t("doctor.wc.next_login"), t("doctor.wc.next_login.fix"))
        return DoctorCheck(name, False, t("doctor.fix_failed", detail=(out.splitlines() or [f"exit {rc}"])[-1][:160]))
    cmd = FIXES.get(key)
    if cmd is None:
        return DoctorCheck(name, False, t("doctor.no_fix"))
    rc, out = probe.run(list(cmd), timeout=10.0)
    if rc == 0:
        return DoctorCheck(name, True, t("doctor.fixed"))
    return DoctorCheck(name, False, t("doctor.fix_failed", detail=(out.splitlines() or [f"exit {rc}"])[-1][:160]))


# --------------------------------------------------------------------------- report

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_IPV4 = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
_TOKEN = re.compile(r"\b[A-Za-z0-9_\-]{32,}\b")


def _token(m: re.Match[str]) -> str:
    """Long random strings are tokens; long hyphenated names (model files) are not."""
    return "<token>" if max(len(part) for part in m.group(0).split("-")) >= 20 else m.group(0)


class Scrubber:
    """Replaces personal data in text: home path, user, host, e-mails, IPs and long tokens."""

    def __init__(self, env: Mapping[str, str] | None = None) -> None:
        env = os.environ if env is None else env
        self.home = str(Path(env.get("HOME") or Path.home()))
        try:
            self.user = env.get("USER") or getpass.getuser()
        except Exception:
            self.user = ""
        self.host = socket.gethostname()

    def __call__(self, text: str) -> str:
        text = text.replace(self.home, "~")
        text = _EMAIL.sub("<email>", text)
        text = _TOKEN.sub(_token, text)
        text = _IPV4.sub("<ip>", text)
        for word, mask in ((self.host, "<host>"), (self.user, "<user>")):
            if word and len(word) >= 3:
                text = re.sub(rf"(?i)\b{re.escape(word)}\b", mask, text)
        return text


def known_names(facts: Mapping[str, Any]) -> list[str]:
    """Names from the cached analysis that must not reach the report: app names and ids,
    MCP server names, project folder names."""
    names: list[str] = []
    for app in facts.get("apps") or []:
        if isinstance(app, Mapping):
            names += [str(app.get("name") or ""), str(app.get("id") or "")]
    names += [str(n) for n in (facts.get("claude") or {}).get("mcps") or []]
    names += [Path(str(p)).name for p in facts.get("projects") or []]
    return [n for n in names if n]


def mcp_file_names(path: Path) -> list[str]:
    """Server names in the assistant's own MCP file (same ``mcpServers`` shape as ~/.claude.json)."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return analysis.mcp_names(data) if isinstance(data, dict) else []


def mask_names(text: str, names: Sequence[str]) -> str:
    """``<name>`` for every known name in ``text`` (longest first: "VS Code" before "Code")."""
    for name in sorted({n for n in names if len(n) >= 3}, key=len, reverse=True):
        text = re.sub(rf"(?i)(?<![\w.-]){re.escape(name)}(?![\w-])", "<name>", text)
    return text


#: Subsystems whose check details are fixed text written here (no user data inside).
OWN_DETAILS = frozenset({"setup"})


def report_text(
    *,
    version: str,
    facts: Mapping[str, Any],
    subsystems: Mapping[str, Mapping[str, Any]],
    checks: Sequence[Mapping[str, Any]],
    log_lines: Sequence[str],
    scrub: Scrubber,
    names: Sequence[str] = (),
) -> str:
    """The report body. Only system facts, states, check names and setup's own details; never
    app names, MCP names, project paths, screen text or speech. Other modules' check names
    are masked with the analysis names plus ``names`` (an MCP check is named after its
    server; pass ``mcp_file_names``)."""
    names = [*known_names(facts), *names]
    system = facts.get("system", facts)
    claude = facts.get("claude") or {}
    lines = [
        f"# {brand.NAME} doctor report",
        f"generated: {time.strftime('%Y-%m-%d %H:%M:%S %z')}",
        f"{brand.SLUG}: {version}   python: {platform.python_version()}",
        f"system: {system.get('pretty') or system.get('os', '?')}; GNOME {system.get('gnome') or '?'}; "
        f"session {system.get('session') or '?'}; kernel {system.get('kernel', '?')}",
        f"hardware: {system.get('cpu', '?')}; {system.get('threads', '?')} threads; "
        f"{system.get('ram_gb', '?')} GB; GPU {', '.join(system.get('gpus') or []) or '?'}",
        f"language: {system.get('language', '?')}; screens: {len(system.get('screens') or [])}; "
        f"accessibility: {system.get('accessibility', '?')}",
        f"claude code: {'installed' if claude.get('installed') else 'missing'} {claude.get('version', '')}; "
        f"signed in: {bool(claude.get('logged_in'))}; MCP servers: {len(claude.get('mcps') or [])}",
        f"apps found: {len(facts.get('apps') or [])}",
        "",
        "## subsystems",
    ]
    for name, sub in subsystems.items():
        # The error text is free text from that module (it may name apps or servers): left out.
        extra = " (error: see the technical log on this PC)" if sub.get("error") else ""
        lines.append(f"- {name}: {sub.get('state', '?')}{extra}")
    lines += ["", "## checks"]
    for check in checks:
        mark = "ok " if check.get("ok") else "BAD"
        own = check.get("subsystem") in OWN_DETAILS
        detail = f" - {check['detail']}" if own and check.get("detail") and not check.get("ok") else ""
        name = str(check.get("name", "")) if own else mask_names(str(check.get("name", "")), names)
        lines.append(f"- [{mark}] {check.get('subsystem', '?')}: {name}{detail}")
    lines += ["", "## last warnings and errors (technical log)"]
    lines += list(log_lines) or ["(none)"]
    return scrub("\n".join(lines) + "\n")


def log_problems(log_dir: Path, limit: int = 40) -> list[str]:
    """Last warning/error lines of the technical log: time, level, logger and the exception
    type. Never the message: messages carry app, server and file names."""
    out: list[str] = []
    for path in sorted(log_dir.glob("daemon.jsonl*"), key=lambda p: p.stat().st_mtime)[-2:]:
        try:
            raw = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for line in raw:
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if rec.get("level") in ("warning", "error", "critical"):
                at = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(rec.get("at", 0))))
                exc = str(rec.get("exc") or "").strip().splitlines()
                kind = exc[-1].split(":", 1)[0].strip() if exc else ""
                kind = kind if re.fullmatch(r"[\w.]{1,80}", kind) else ""
                out.append(f"{at} {rec.get('level')} {rec.get('logger')}" + (f": {kind}" if kind else ""))
    return out[-limit:]


def write_report(state_dir: Path, text: str) -> Path:
    state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = state_dir / f"doctor-report-{time.strftime('%Y%m%d-%H%M%S')}.txt"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)
    return path
