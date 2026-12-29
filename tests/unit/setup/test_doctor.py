"""jarvis doctor (plan 541-549) and --report without personal data (plan 2678-2680)."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from linux_jarvis.paths import Paths
from linux_jarvis.setup import doctor

GOOD_FACTS = {
    "os": "Ubuntu", "os_id": "ubuntu", "os_version": "26.04", "pretty": "Ubuntu 26.04 LTS",
    "desktop": "ubuntu:GNOME", "session": "wayland", "gnome": "50.1",
    "claude": {"installed": True, "version": "2.1.353", "version_ok": True, "logged_in": True, "mcps": []},
}  # fmt: skip


class FakeProbe(doctor.Probe):
    def __init__(self, home: Path, *, commands: dict[str, tuple[int, str]] | None = None,
                 settings: dict[str, str] | None = None, have: set[str] | None = None,
                 files: set[Path] | None = None, env: dict[str, str] | None = None) -> None:  # fmt: skip
        super().__init__(env=env if env is not None else {"HOME": str(home), "PATH": "/usr/bin"})
        self.commands = commands or {}
        self.settings = settings or {}
        self.have = have if have is not None else {"tmux", "bwrap", "parec"}
        self.files = files or set()
        self.ran: list[list[str]] = []

    def run(self, cmd: Sequence[str], timeout: float = 3.0) -> tuple[int, str]:
        self.ran.append(list(cmd))
        for prefix, result in self.commands.items():
            if " ".join(cmd).startswith(prefix):
                return result
        return 0, ""

    def which(self, name: str) -> bool:
        return name in self.have

    def exists(self, path: Path) -> bool:
        return path in self.files or path.exists()

    def gsetting(self, schema: str, key: str) -> str:
        return self.settings.get(f"{schema} {key}", "")


def all_good(tmp_path: Path, jpaths: Paths) -> FakeProbe:
    keys = str(list(doctor.KEYBINDING_PATHS))
    acp = doctor.acp_binary(jpaths)
    for f in doctor.MODEL_FILES:
        (jpaths.models_dir / f).parent.mkdir(parents=True, exist_ok=True)
        (jpaths.models_dir / f).write_text("x")
    unit = tmp_path / ".config/systemd/user/jarvis.service"
    typelib = Path("/usr/lib/x86_64-linux-gnu/girepository-1.0") / doctor.APPINDICATOR_TYPELIB
    return FakeProbe(
        tmp_path,
        commands={
            "gnome-extensions info": (0, "window-calls@domandoman.xyz\n  State: ACTIVE"),
            f"{acp} --version": (0, doctor.ACP_VERSION),
            "systemctl --user is-enabled": (0, "enabled"),
        },
        settings={
            "org.gnome.desktop.interface toolkit-accessibility": "true",
            "org.gnome.settings-daemon.plugins.media-keys custom-keybindings": keys,
        },
        files={acp, unit, typelib},
    )


def test_every_check_passes_on_a_complete_install(tmp_path: Path, jpaths: Paths, monkeypatch: Any) -> None:
    monkeypatch.delenv("JARVIS_HOME")
    checks = doctor.run_checks(jpaths, all_good(tmp_path, jpaths), GOOD_FACTS)
    assert [(c.key, c.result.ok) for c in checks if not c.result.ok] == []
    assert len(checks) == 11


def test_problems_say_what_and_how_to_fix(tmp_path: Path, jpaths: Paths) -> None:
    probe = FakeProbe(tmp_path, commands={"gnome-extensions info": (2, "Extension does not exist"),
                                          "bwrap": (1, "bwrap: setting up uid map: Permission denied")},
                      have={"bwrap"})  # fmt: skip
    facts = {**GOOD_FACTS, "session": "x11", "claude": {**GOOD_FACTS["claude"], "logged_in": False}}
    by_key = {c.key: c.result for c in doctor.run_checks(jpaths, probe, facts)}
    assert not by_key["system"].ok and "x11" in by_key["system"].detail
    assert by_key["a11y"].fixable and "browser" in by_key["a11y"].fix
    assert not by_key["window_calls"].ok and "install.sh" in by_key["window_calls"].fix
    assert by_key["packages"].detail == "Missing: tmux, parec."
    assert by_key["packages"].fix == "Install them: sudo apt install tmux pulseaudio-utils"
    assert "Permission denied" in by_key["box"].detail
    assert by_key["claude"].fix == "Sign in: claude auth login"
    assert not by_key["acp"].ok and not by_key["models"].ok
    assert by_key["login"].fix == "Run the installer: packaging/install.sh"
    manual = FakeProbe(tmp_path, env={"HOME": str(tmp_path), "JARVIS_HOME": str(tmp_path)})
    assert doctor.check_login(manual).result.ok  # a manual run does not use the service
    for check in by_key.values():
        if not check.ok:
            assert check.detail and check.fix, check.name


def test_window_calls_off_is_fixable_and_unsupported_gnome_is_said(tmp_path: Path, jpaths: Paths) -> None:
    probe = FakeProbe(tmp_path, commands={"gnome-extensions info": (0, "State: INACTIVE")})
    check = doctor.check_window_calls(probe, "50.1")
    assert (check.result.ok, check.result.fixable) == (False, True)
    meta = tmp_path / ".local/share/gnome-shell/extensions" / doctor.WINDOW_CALLS_UUID / "metadata.json"
    meta.parent.mkdir(parents=True)
    meta.write_text(json.dumps({"version": 22, "shell-version": ["45", "46", "47"]}))
    check = doctor.check_window_calls(probe, "50.1")
    assert not check.result.ok and "GNOME 50" in check.result.detail


def test_fix_runs_only_the_known_command(tmp_path: Path) -> None:
    probe = FakeProbe(tmp_path)
    assert doctor.fix("a11y", "App reading", probe).ok
    assert probe.ran[-1] == ["gsettings", "set", "org.gnome.desktop.interface", "toolkit-accessibility", "true"]
    assert not doctor.fix("models", "Voice models", probe).ok
    assert len(probe.ran) == 1
    failing = FakeProbe(tmp_path, commands={"gsettings set": (1, "No such schema")},
                        settings={"org.gnome.shell enabled-extensions": "@as []"})  # fmt: skip
    result = doctor.fix("window_calls", "Window Calls", failing)
    assert not result.ok and "No such schema" in result.detail


def test_window_calls_fix_uses_the_setting_like_the_installer(tmp_path: Path) -> None:
    """``gnome-extensions enable`` fails on Wayland before the next login (install.sh step 6)."""
    key = "org.gnome.shell enabled-extensions"
    probe = FakeProbe(tmp_path, commands={"gnome-extensions info": (2, "Extension does not exist")},
                      settings={key: "['ding@rastersoft.com']"})  # fmt: skip
    meta = tmp_path / ".local/share/gnome-shell/extensions" / doctor.WINDOW_CALLS_UUID / "metadata.json"
    meta.parent.mkdir(parents=True)
    meta.write_text(json.dumps({"version": 22, "shell-version": ["50"]}))
    assert doctor.check_window_calls(probe, "50.1").result.fixable
    result = doctor.fix("window_calls", "Window Calls", probe)
    assert result.ok and result.fix == "Log out and back in."
    assert probe.ran[-1] == ["gsettings", "set", "org.gnome.shell", "enabled-extensions",
                             "['ding@rastersoft.com', 'window-calls@domandoman.xyz']"]  # fmt: skip
    assert not any(c[:2] == ["gnome-extensions", "enable"] for c in probe.ran)
    probe.settings[key] = "['ding@rastersoft.com', 'window-calls@domandoman.xyz']"
    after = doctor.check_window_calls(probe, "50.1").result
    assert not after.ok and not after.fixable and "next login" in after.detail
    unreadable = FakeProbe(tmp_path, commands={"gnome-extensions info": (2, "")})
    assert not doctor.fix("window_calls", "Window Calls", unreadable).ok
    assert not any(c[:2] == ["gsettings", "set"] for c in unreadable.ran)  # never drops other extensions


def test_report_has_no_personal_data(tmp_path: Path) -> None:
    env = {"HOME": "/home/ana", "USER": "ana"}
    scrub = doctor.Scrubber(env)
    scrub.host = "ana-laptop"
    log = tmp_path / "log"
    log.mkdir()
    (log / "daemon.jsonl").write_text(
        "\n".join(
            json.dumps(r)
            for r in [
                {"at": 1, "level": "info", "logger": "x", "msg": "fine"},
                {"at": 2, "level": "error", "logger": "core", "msg": "cannot read /home/ana/notes.txt for ana@x.com"},
                {
                    "at": 2.5,
                    "level": "warning",
                    "logger": "linux_jarvis.integrations.mcp.backend",
                    "msg": "server secret-crm failed",
                    "exc": "Traceback...\nConnectionRefusedError: [Errno 111] x",
                },
                {
                    "at": 3,
                    "level": "warning",
                    "logger": "mcp",
                    "msg": "token sk_" + "live_abcdefghijklmnopqrstuvwxyz0123456789",  # split: GitHub push protection
                },
            ]
        )
    )
    text = doctor.report_text(
        version="0.1.0",
        facts={"system": {"pretty": "Ubuntu 26.04", "gnome": "50.1", "session": "wayland"},
               "claude": {"installed": True, "mcps": ["plane", "secret-crm"]},
               "apps": [{"id": "org.bank.Private", "name": "Private Bank"}],
               "projects": ["/home/ana/dev/top-secret"]},
        subsystems={"setup": {"state": "running", "error": ""},
                    "voice": {"state": "failed", "error": "no mic in Private Bank call"}},
        checks=[{"subsystem": "setup", "name": "Models", "ok": False, "detail": "missing in /home/ana/.local/share"},
                {"subsystem": "mcp", "name": "MCP secret-crm", "ok": False, "detail": "secret-crm: 401 for ana"},
                {"subsystem": "mcp", "name": "MCP own-tracker", "ok": False, "detail": "down"},
                {"subsystem": "desktop", "name": "Private Bank windows", "ok": True, "detail": ""}],
        log_lines=doctor.log_problems(log),
        scrub=scrub,
        names=["own-tracker"],
    )  # fmt: skip
    for personal in ("ana", "/home/", "ana@x.com", "sk_live", "secret-crm", "Private Bank", "top-secret",
                     "own-tracker", "notes.txt", "401"):  # fmt: skip
        assert personal not in text, personal
    assert "MCP servers: 2" in text and "apps found: 1" in text
    assert "voice: failed (error: see the technical log on this PC)" in text
    assert "- [BAD] mcp: MCP <name>" in text and "- [ok ] desktop: <name> windows" in text
    assert "warning linux_jarvis.integrations.mcp.backend: ConnectionRefusedError" in text
    assert "~/.local/share" in text
    assert (
        scrub("missing sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8")
        == "missing sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8"
    )
    path = doctor.write_report(tmp_path / "state", text)
    assert path.stat().st_mode & 0o777 == 0o600
