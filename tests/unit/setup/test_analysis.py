"""P1: the first analysis reads the system, never content, in under 5 s, without Claude."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest

from linux_jarvis.setup import analysis

FAKE_APPS = [
    {"id": "firefox", "name": "Firefox", "categories": ["Network", "WebBrowser"], "exe": "firefox"},
    {"id": "org.telegram.desktop", "name": "Telegram", "categories": ["InstantMessaging"], "exe": "telegram"},
    {"id": "bitwarden", "name": "Bitwarden", "categories": ["Utility"], "exe": "bitwarden"},
    {"id": "org.gnome.Ptyxis", "name": "Terminal", "categories": ["System", "TerminalEmulator"], "exe": "ptyxis"},
]


def fake_gio(problems: list[str]) -> dict[str, Any]:
    return {
        "apps": FAKE_APPS,
        "browser": "firefox",
        "editor": "org.gnome.TextEditor",
        "pinned": ["firefox", "not-installed"],
        "accessibility": True,
        "text_scale": 1.25,
        "keyboard": ["br"],
        "terminal_setting": "",
        "folders": {},
        "gnome": "50.1",
        "screens": [{"connector": "eDP-1", "width": 1920, "height": 1200, "scale": 1.0, "primary": True}],
    }


def fake_home(tmp_path: Path) -> dict[str, str]:
    home = tmp_path / "home"
    (home / ".local/share/gnome-shell").mkdir(parents=True)
    (home / ".local/share/gnome-shell/application_state").write_text(
        '<?xml version="1.0"?><application-state><context id="">'
        '<application id="org.telegram.desktop.desktop" score="40" last-seen="1700000000"/>'
        '<application id="firefox.desktop" score="90" last-seen="1700000100"/>'
        "</context></application-state>"
    )
    (home / ".claude.json").write_text(
        json.dumps(
            {
                "oauthAccount": {"emailAddress": "someone@example.com"},
                "mcpServers": {"plane": {"env": {"PLANE_TOKEN": "secret-value-123"}}},
                "projects": {"/x": {"mcpServers": {"outline": {"headers": {"Authorization": "Bearer zzz"}}}}},
            }
        )
    )
    (home / "dev/app/.git").mkdir(parents=True)
    (home / "dev/group/lib/.git").mkdir(parents=True)
    return {"HOME": str(home), "PATH": "/usr/bin:/bin", "XDG_SESSION_TYPE": "wayland", "LANG": "pt_BR.UTF-8",
            "XDG_CURRENT_DESKTOP": "ubuntu:GNOME"}  # fmt: skip


def test_whole_analysis_is_fast_and_complete(tmp_path: Path) -> None:
    env = fake_home(tmp_path)
    started = time.monotonic()
    data = analysis.analyze(env, gio=fake_gio)
    assert time.monotonic() - started < analysis.TIME_BUDGET
    assert data["system"]["session"] == "wayland"
    assert data["system"]["gnome"] == "50.1"
    assert data["system"]["language"] == "pt_BR"
    assert data["system"]["keyboard"] == ["br"]
    assert data["system"]["ram_gb"] > 0
    assert data["defaults"]["terminal"] == "org.gnome.Ptyxis"
    assert data["pinned"] == ["firefox"]
    assert data["most_used"][:2] == ["firefox", "org.telegram.desktop"]
    assert sorted(data["projects"]) == [str(Path(env["HOME"]) / "dev/app"), str(Path(env["HOME"]) / "dev/group/lib")]
    suggestions = {a["id"]: a["suggestion"] for a in data["apps"]}
    assert suggestions == {
        "firefox": "allowed",
        "org.telegram.desktop": "on_request",
        "bitwarden": "blocked",
        "org.gnome.Ptyxis": "allowed",
    }
    assert data["apps"][0]["id"] == "firefox"  # pinned first


def test_claude_mcps_are_names_only(tmp_path: Path) -> None:
    env = fake_home(tmp_path)
    claude = analysis.collect_claude(env)
    assert claude["logged_in"] is True
    assert claude["mcps"] == ["outline", "plane"]
    dumped = json.dumps(claude)
    for secret in ("secret-value-123", "Bearer", "someone@example.com", "PLANE_TOKEN"):
        assert secret not in dumped


def test_claude_missing_and_logged_out(tmp_path: Path) -> None:
    env = {"HOME": str(tmp_path), "PATH": str(tmp_path)}
    claude = analysis.collect_claude(env)
    assert claude == {
        "installed": False,
        "path": "",
        "version": "",
        "version_ok": False,
        "logged_in": False,
        "mcps": [],
    }


def test_claude_version_gate(tmp_path: Path) -> None:
    fake = tmp_path / "bin/claude"
    fake.parent.mkdir()
    fake.write_text("#!/bin/sh\necho '2.1.300 (Claude Code)'\n")
    fake.chmod(0o755)
    claude = analysis.collect_claude({"HOME": str(tmp_path), "PATH": str(fake.parent)})
    assert (claude["installed"], claude["version"], claude["version_ok"]) == (True, "2.1.300", False)


def test_pipewire_graph_gives_microphones_and_outputs() -> None:
    objects = [
        {"type": "PipeWire:Interface:Metadata", "props": {"metadata.name": "default"},
         "metadata": [{"key": "default.audio.source", "value": {"name": "usb.mic"}},
                      {"key": "default.audio.sink", "value": {"name": "spk"}}]},
        {"type": "PipeWire:Interface:Node", "info": {"props": {"media.class": "Audio/Source", "node.name": "laptop.mic",
                                                               "node.description": "Laptop Mic"}}},
        {"type": "PipeWire:Interface:Node", "info": {"props": {"media.class": "Audio/Source", "node.name": "usb.mic",
                                                               "node.description": "USB Mic"}}},
        {"type": "PipeWire:Interface:Node", "info": {"props": {"media.class": "Audio/Sink", "node.name": "spk",
                                                               "node.description": "Speakers"}}},
        {"type": "PipeWire:Interface:Node", "info": {"props": {"media.class": "Stream/Output/Audio"}}},
    ]  # fmt: skip
    audio = analysis.parse_pw_dump(objects)
    assert audio["default_microphone"] == "USB Mic"
    assert audio["default_output"] == "Speakers"
    assert [m["name"] for m in audio["microphones"]] == ["Laptop Mic", "USB Mic"]


def test_default_terminal_follows_xdg_terminals_list(tmp_path: Path) -> None:
    (tmp_path / ".config").mkdir()
    (tmp_path / ".config/gnome-xdg-terminals.list").write_text("# mine\nkitty.desktop\norg.gnome.Ptyxis.desktop\n")
    env = {"HOME": str(tmp_path), "XDG_CURRENT_DESKTOP": "ubuntu:GNOME"}
    ids = {"org.gnome.Ptyxis", "com.mitchellh.ghostty"}
    assert analysis.default_terminal(env, ids, "", ["com.mitchellh.ghostty"]) == "org.gnome.Ptyxis"
    assert analysis.default_terminal({"HOME": str(tmp_path / "x")}, {"a"}, "", ["a"]) == "a"


def test_a_failing_collector_is_reported_not_fatal(tmp_path: Path) -> None:
    def broken(problems: list[str]) -> dict[str, Any]:
        raise RuntimeError("no session bus")

    data = analysis.analyze(fake_home(tmp_path), gio=broken)
    assert any(p.startswith("gnome: no session bus") for p in data["problems"])
    assert data["apps"] == []
    assert data["system"]["os"]  # the other collectors still ran


def test_fingerprint_changes_with_the_release(tmp_path: Path) -> None:
    rel = tmp_path / "os-release"
    rel.write_text('VERSION_ID="24.04"\n')
    first = analysis.fingerprint(rel, tmp_path / "no-shell")
    rel.write_text('VERSION_ID="24.10"\n')
    assert analysis.fingerprint(rel, tmp_path / "no-shell") != first


@pytest.mark.parametrize(("voice", "name"), [("pt-BR-AntonioNeural", "Antonio"), ("en-GB-RyanNeural", "Ryan")])
def test_voice_name(voice: str, name: str) -> None:
    assert analysis.voice_name(voice) == name
