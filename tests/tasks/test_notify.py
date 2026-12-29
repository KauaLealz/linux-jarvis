"""The lab's notification stand-in (notify.py) and the fixtures that act like real programs.

Each test runs its own empty dbus-daemon: nothing reaches your desktop's notifications.
"""

from __future__ import annotations

import asyncio
import shutil
import subprocess
import threading
import time
import types
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.tasks import fixtures
from tests.tasks.model import press
from tests.tasks.notify import NotificationServer


@pytest.fixture
def bus(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    if shutil.which("dbus-daemon") is None:
        pytest.skip("dbus-daemon is not installed")
    sock = tmp_path / "bus"
    address = f"unix:path={sock}"
    proc = subprocess.Popen(["dbus-daemon", "--session", "--nofork", "--nopidfile", f"--address={address}"])
    try:
        deadline = time.monotonic() + 5
        while not sock.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", address)
        yield address
    finally:
        proc.terminate()
        proc.wait(5)


def ask_new_app(app: str, label: str, seconds: float = 5.0) -> object:
    """Jarvis's own new-app question (desktop/windows.py), as the daemon sends it."""
    import linux_jarvis.desktop.strings  # noqa: F401  (registers the question's words)
    from linux_jarvis.desktop.windows import NotificationAsker

    async def go() -> object:
        try:
            return await asyncio.wait_for(NotificationAsker().ask(app, label), seconds)
        except TimeoutError:
            return "no answer"

    return asyncio.run(go())


def test_the_person_presses_the_button_the_task_names(bus: str) -> None:
    from linux_jarvis.policy.types import AppPermission

    server = NotificationServer(bus).start()
    try:
        server.begin([press("Prova 30", button=("Bloquear", "Block"))])
        assert ask_new_app("br.dev.jarvis.Prova30", "Prova 30") is AppPermission.BLOCKED
        shown = server.log()
        assert len(shown) == 1 and shown[0]["pressed"] in ("Bloquear", "Block") and shown[0]["closed"]
    finally:
        server.close()


def test_a_notification_the_task_does_not_name_stays_unanswered(bus: str) -> None:
    server = NotificationServer(bus).start()
    try:
        server.begin([press("Firefox", button=("Liberar", "Allow"))])
        assert ask_new_app("org.gnome.Calculator", "Calculadora", seconds=2) == "no answer"
        assert [n["pressed"] for n in server.log()] == [""]
        server.begin(())  # a new task forgets what the last one saw
        assert server.log() == []
    finally:
        server.close()


def test_a_click_step_waits_for_its_notification(bus: str) -> None:
    from linux_jarvis.policy.types import AppPermission

    server = NotificationServer(bus).start()
    server.begin(())
    try:
        answer: list[object] = []
        asking = threading.Thread(target=lambda: answer.append(ask_new_app("x.Prova", "Prova 30")))
        asking.start()
        shown = server.press_when(press("Prova 30", button=("Liberar", "Allow")), 5)
        asking.join(10)
        assert shown is not None and shown.pressed in ("Liberar", "Allow")
        assert answer == [AppPermission.ALLOWED]
        assert server.press_when(press("nunca", button="Liberar"), 0.5) is None
    finally:
        server.close()


def test_it_never_takes_the_name_from_a_running_server(bus: str) -> None:
    first = NotificationServer(bus).start()
    try:
        with pytest.raises(RuntimeError, match="another notification server owns"):
            NotificationServer(bus).start()
    finally:
        first.close()


def test_the_lab_file_hides_gnomes_notification_service() -> None:
    service = Path(__file__).with_name("lab") / "dbus-1" / "services" / "org.gnome.Shell.Notifications.service"
    text = service.read_text()
    assert "Name=org.gnome.Shell.Notifications" in text and "Exec=/bin/true" in text


def test_the_picture_app_is_installed_like_a_real_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A .desktop file named after the app id, and the id as program name: Jarvis knows the
    window as br.dev.jarvis.Prova30, not as the interpreter (python3.14)."""
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    started: list[list[str]] = []
    monkeypatch.setattr(fixtures, "spawn", lambda run, argv, key: started.append(argv))
    run = types.SimpleNamespace(fx=tmp_path / "fx", notes={})
    fixtures.image_app(run, "br.dev.jarvis.Prova30", "Prova 30", tmp_path / "fx" / "nunca.txt")  # type: ignore[arg-type]
    entry = tmp_path / "data" / "applications" / "br.dev.jarvis.Prova30.desktop"
    text = entry.read_text()
    assert "Name=Prova 30" in text and "StartupWMClass=br.dev.jarvis.Prova30" in text
    assert '"Prova 30"' in text and started[0][2:4] == ["br.dev.jarvis.Prova30", "Prova 30"]
    assert "GLib.set_prgname(APP_ID)" in fixtures.IMAGE_APP
    assert fixtures.IMAGE_APP.index("set_prgname") < fixtures.IMAGE_APP.index("Gtk.Application(")
    fixtures.stop_all(run)  # type: ignore[arg-type]
    assert not entry.exists()


def cpu_ticks(pid: int) -> int:
    """utime + stime of ``pid`` in clock ticks (/proc/<pid>/stat fields 14 and 15)."""
    fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    return int(fields[11]) + int(fields[12])


def test_the_busy_process_runs_under_its_own_name(tmp_path: Path) -> None:
    """Task 2's fixture: a process named prova-lenta that stays up and uses a full core."""
    run = types.SimpleNamespace(fx=tmp_path, notes={})
    fixtures.busy_process(run, "prova-lenta")  # type: ignore[arg-type]
    try:
        proc = run.notes["procs"]["prova-lenta"]
        time.sleep(1.0)
        assert proc.poll() is None, "it exited at once"
        assert Path(f"/proc/{proc.pid}/comm").read_text().strip() == "prova-lenta"
        before = cpu_ticks(proc.pid)
        time.sleep(1.0)
        assert cpu_ticks(proc.pid) - before >= 50, "not busy"  # 100 ticks a second: half a core at least
    finally:
        fixtures.stop_all(run)  # type: ignore[arg-type]
