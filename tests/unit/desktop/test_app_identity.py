"""App identity: an interpreter is never the app (acceptance task 30)."""

from __future__ import annotations

from typing import Any, ClassVar

import pytest

from linux_jarvis.desktop import windows
from linux_jarvis.desktop.appid import interpreted_app, is_generic, looks_like_app_id
from linux_jarvis.desktop.windows import AppResolver


class _Info:
    def __init__(self, desktop_id: str, name: str) -> None:
        self._id, self._name = desktop_id, name

    def get_id(self) -> str:
        return self._id

    def get_display_name(self) -> str:
        return self._name

    def get_name(self) -> str:
        return self._name

    def get_categories(self) -> str:
        return ""


class _Desktop(AppResolver):
    """This machine's desktop files: Python ships ``python3.14.desktop``, which Gio's
    fuzzy search returns for "python3" (what a GTK 4 script calls itself)."""

    FILES: ClassVar[dict[str, _Info]] = {
        "python3.14": _Info("python3.14.desktop", "Python (v3.14)"),
        "org.gnome.TextEditor": _Info("org.gnome.TextEditor.desktop", "Text Editor"),
    }

    def _info(self, desktop_id: str) -> Any:
        return self.FILES.get(desktop_id)

    def _by_wm_class(self, wm_class: str) -> Any:
        return None

    def _search(self, text: str) -> Any:
        if "python" in text:
            return self.FILES["python3.14"]
        if "text-editor" in text:
            return self.FILES["org.gnome.TextEditor"]
        return None


@pytest.fixture
def cmdline(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> dict[int, list[str]]:
    """/proc/<pid>/cmdline and cgroup of fake processes (no systemd scope)."""
    procs: dict[int, list[str]] = {}
    real = windows.Path

    def fake_path(p: str) -> Any:
        if p.startswith("/proc/"):
            pid, what = p.split("/")[2:4]
            f = tmp_path / f"{pid}-{what}"
            if what == "cmdline" and int(pid) in procs:
                f.write_bytes("\0".join(procs[int(pid)]).encode() + b"\0")
            return f
        return real(p)

    monkeypatch.setattr(windows, "Path", fake_path)
    return procs


def test_a_gtk4_app_without_desktop_file_is_known_by_its_own_id(cmdline: dict[int, list[str]]) -> None:
    cmdline[4242] = ["/usr/bin/python3", "/home/ana/provas/image_app.py", "br.dev.jarvis.Prova30"]
    meta = _Desktop().resolve(name="python3", pid=4242, app_id="br.dev.jarvis.Prova30")
    assert meta.id == "br.dev.jarvis.Prova30"
    assert meta.label == "br.dev.jarvis.Prova30"


def test_an_interpreter_is_never_the_app_even_with_its_own_desktop_file(cmdline: dict[int, list[str]]) -> None:
    cmdline[7] = ["/usr/bin/python3", "/home/ana/bin/painel.py"]
    for name in ("python3", "python3.14"):
        meta = _Desktop().resolve(name=name, pid=7)
        assert meta.id == "painel", name
    cmdline[8] = ["/usr/bin/python3", "-c", "import gi"]
    assert _Desktop().resolve(name="python3", pid=8).id == "python3-8"  # asked on its own, covers nothing else
    assert _Desktop().resolve(name="Unnamed", pid=8).id == "Unnamed-8"  # GTK's name for an app without one
    assert _Desktop().resolve(wm_class="python3.14", pid=7).id == "painel"


def test_known_apps_keep_their_desktop_id(cmdline: dict[int, list[str]]) -> None:
    cmdline[9] = ["/usr/bin/gnome-text-editor", "erro.txt"]
    assert _Desktop().resolve(name="gnome-text-editor", pid=9, app_id="org.gnome.TextEditor").id == (
        "org.gnome.TextEditor"
    )
    assert _Desktop().resolve(name="gnome-text-editor", pid=9).id == "org.gnome.TextEditor"


@pytest.mark.parametrize(
    ("argv", "app"),
    [
        (["/usr/bin/python3", "/x/image_app.py", "a"], "image_app"),
        (["python3.14", "-u", "-W", "ignore", "tool.py"], "tool"),
        (["python3", "-m", "http.server"], "http.server"),
        (["/usr/bin/env", "LANG=C", "python3", "app.py"], "app"),
        (["node", "--require", "x", "/srv/server.mjs"], "server"),
        (["java", "-jar", "/opt/ide/ide.jar"], "ide"),
        (["java", "-cp", "lib/*", "com.example.Main"], "com.example.Main"),
        (["bash", "-c", "echo"], None),
        (["python3"], None),
        (["/usr/bin/gnome-text-editor", "erro.txt"], None),
        ([], None),
    ],
)  # fmt: skip
def test_the_program_an_interpreter_runs(argv: list[str], app: str | None) -> None:
    assert interpreted_app(argv) == app


def test_interpreters_and_app_ids() -> None:
    generic = ("python3.14", "/usr/bin/python3", "python3.14.desktop", "node", "java", "sh", "bash", "gjs", "Unnamed")
    for name in generic:
        assert is_generic(name), name
    for name in ("firefox", "org.gnome.TextEditor", "node-red", "javaws", "shotwell", ""):
        assert not is_generic(name), name
    assert looks_like_app_id("br.dev.jarvis.Prova30")
    assert not looks_like_app_id("python3")
    assert not looks_like_app_id("my window")
