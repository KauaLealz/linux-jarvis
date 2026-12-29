"""packaging/install.sh, never for real: --dry-run prints the 11 steps and changes nothing."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[3] / "packaging/install.sh"
STEP = re.compile(r"^\[(\d+)/11\] (.*)$")
#: The script reads the host: gnome-extensions and the shell's and media keys' settings.
#: A CI runner has none of them (the desktop job has GNOME, these run on a GNOME host).
SCHEMAS = ("org.gnome.shell", "org.gnome.settings-daemon.plugins.media-keys")
GNOME_HOST = shutil.which("gnome-extensions") is not None and all(
    subprocess.run(["gsettings", "list-keys", s], capture_output=True, check=False).returncode == 0 for s in SCHEMAS
)


def dry_run(tmp_path: Path, *args: str, extra_env: dict[str, str] | None = None) -> str:
    if not GNOME_HOST:
        pytest.skip("needs a GNOME host: gnome-extensions and the shell's settings")
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("XDG_DATA", "XDG_CONFIG", "XDG_STATE", "JARVIS_"))}
    env["HOME"] = str(home)
    # the session step 1 asks for, whatever session runs the tests (ssh, a terminal in CI)
    env |= {"XDG_CURRENT_DESKTOP": "ubuntu:GNOME", "XDG_SESSION_TYPE": "wayland"}
    env.update(extra_env or {})
    out = subprocess.run(["bash", str(SCRIPT), "--dry-run", "--yes", *args], env=env, capture_output=True, text=True,
                         timeout=60, check=False)  # fmt: skip
    assert out.returncode == 0, out.stderr + out.stdout
    assert not any(home.rglob("*")), "a dry run must not create files"
    return re.sub(r"\x1b\[[0-9;]*m", "", out.stdout)


def test_syntax() -> None:
    subprocess.run(["bash", "-n", str(SCRIPT)], check=True)


def steps(text: str) -> dict[int, list[str]]:
    found: dict[int, list[str]] = {}
    current = 0
    for line in text.splitlines():
        m = STEP.match(line)
        if m:
            current = int(m.group(1))
            found[current] = [m.group(2)]
        elif current:
            found[current].append(line)
    return found


@pytest.mark.skipif(not Path("/etc/os-release").exists(), reason="needs an Ubuntu host for step 1")
def test_dry_run_shows_all_eleven_steps_and_sudo_only_in_2_and_3(tmp_path: Path) -> None:
    text = dry_run(tmp_path)
    found = steps(text)
    assert sorted(found) == list(range(1, 12))
    for n, lines in found.items():
        if n not in (2, 3):
            assert not any("sudo " in line for line in lines if line.strip().startswith("$")), n
    joined = "\n".join(found[4])
    assert "--system-site-packages" in joined and "uv sync --frozen --no-dev" in joined
    assert "must be 2822464cf5d98510b2e46c8dee2586e0947236dc78f5e28d3cd47ea698a2327f" in "\n".join(found[5])
    assert "CLAUDE_CODE_EXECUTABLE=" in "\n".join(found[5])
    assert "window-calls@domandoman.xyz" in "\n".join(found[6])
    assert "playerctl" in found[2][1] and "pulseaudio-utils" in found[2][1]  # voice: media keys, parec
    seven = "\n".join(found[7])
    assert "remember TOOLKIT_ACCESSIBILITY" in seven and "toolkit-accessibility true" in seven
    assert "<Super>j" in seven and "<Super><Shift>j" in seven
    assert "hotkeys.install(exe=sys.argv[1])" in seven and "custom-keybindings" not in seven  # voice's code
    eight = "\n".join(found[8])
    assert eight.count("must be ") == 4
    models = f"{tmp_path}/home/.local/share/jarvis/models"
    assert f"-o {models}/wakeword/hey_jarvis.onnx.part" in eight
    assert f"mv {models}/sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8 {models}/parakeet-tdt-0.6b-v3-int8" in eight
    assert f"mv {models}/vits-piper-pt_BR-faber-medium-int8 {models}/tts/vits-piper-pt_BR-faber-medium-int8" in eight
    assert f"linux_jarvis.audio.models.verify({models})" in eight
    assert "systemctl --user enable jarvis.service" in "\n".join(found[11])
    assert "venv.conf" not in "\n".join(found[11])  # the default root matches the unit's ExecStart


@pytest.mark.skipif(not Path("/etc/os-release").exists(), reason="needs an Ubuntu host for step 1")
def test_another_install_root_gets_its_own_exec_start(tmp_path: Path) -> None:
    root = tmp_path / "elsewhere"
    eleven = "\n".join(steps(dry_run(tmp_path, extra_env={"JARVIS_INSTALL_ROOT": str(root)}))[11])
    assert f'venv.conf: ExecStart="{root}/venv/bin/python" -m linux_jarvis.daemon' in eleven


@pytest.mark.skipif(not Path("/etc/os-release").exists(), reason="needs an Ubuntu host for step 1")
def test_fresh_ubuntu_gets_git_curl_uv_and_claude_code_from_the_installer(tmp_path: Path) -> None:
    """A fresh Ubuntu has none of them; nothing must be installed by hand first."""
    bare = os.pathsep.join(
        d for d in os.environ["PATH"].split(os.pathsep) if not any((Path(d) / x).exists() for x in ("uv", "claude"))
    )
    found = steps(dry_run(tmp_path, extra_env={"PATH": bare}))
    assert " git curl" in found[2][1]
    four = "\n".join(found[4])
    assert "releases/download/0.12.0/uv-" in four and f"tar -xzf {tmp_path}/home/.local/share/linux-jarvis/bin/" in four
    five = "\n".join(found[5])
    assert "curl -fsSL https://claude.ai/install.sh | bash" in five


def test_models_land_where_voice_reads_them() -> None:
    """Every required file in audio/models.py sits under a place the installer fills."""
    from linux_jarvis.audio import models

    places = [line.split('"')[1].split("|")[0] for line in SCRIPT.read_text().split("MODELS=(")[1].split(")")[0]
              .splitlines() if line.strip().startswith('"')]  # fmt: skip
    assert len(places) == 4
    for f in models.FILES:
        assert any(f.path == p or f.path.startswith(p + "/") for p in places), f.path


def test_remove_takes_out_only_the_two_shortcuts_with_voices_code(tmp_path: Path) -> None:
    root = tmp_path / "root"
    python = root / "venv/bin/python"
    python.parent.mkdir(parents=True)
    python.write_text("#!/bin/sh\nexit 0\n")
    python.chmod(0o755)
    text = dry_run(tmp_path, "--remove", extra_env={"JARVIS_INSTALL_ROOT": str(root)})
    assert f"$ {python} -c from linux_jarvis.audio import hotkeys; hotkeys.restore()" in text
    assert "custom-keybindings" not in text  # never the list saved at install time


def test_remove_asks_before_deleting_memory_and_config(tmp_path: Path) -> None:
    text = dry_run(tmp_path, "--remove")
    assert "systemctl --user disable --now jarvis.service" in text
    assert "Delete your memory and settings too? This cannot be undone. [y/N] n (default)" in text
    assert "Kept. Delete them later with:" in text
    assert not re.search(r"\$ rm -rf \S*/\.config/jarvis", text)


def test_fallback_apparmor_profile_confines_what_bwrap_starts() -> None:
    profile = (SCRIPT.parent / "apparmor/jarvis-bwrap").read_text()
    assert "flags=(unconfined)" not in profile
    assert "-> &jarvis_bwrap//&jarvis_unpriv_bwrap" in profile and "audit deny capability" in profile


def test_unknown_option_says_how_to_fix() -> None:
    out = subprocess.run(["bash", str(SCRIPT), "--frobnicate"], capture_output=True, text=True, check=False)
    assert out.returncode == 2 and "--help" in out.stderr
