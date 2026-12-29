"""Probe (not a pytest test): which app id Jarvis gives a GTK 4 script without a .desktop
file, run by python3 (acceptance task 30), and a known app, in an isolated headless GNOME.

Run inside tests/desktop/probe_headless_run.sh, e.g.
  tests/desktop/probe_headless_run.sh /usr/bin/python3 tests/desktop/probe_app_identity.py
Evidence: docs/dev/evidence/desktop-watch-fix-pass.md.
"""

# ruff: noqa
# pyright: basic, reportMissingImports=false
import os, subprocess, sys, tempfile, time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))
from linux_jarvis.desktop import atspi
from linux_jarvis.desktop.windows import AppResolver, _frames_with_apps
from tests.tasks.fixtures import IMAGE_APP

work = Path(tempfile.mkdtemp(prefix="jarvis-appid-"))
# The worst case: a script that never names itself (no set_prgname, no .desktop file).
(work / "image_app.py").write_text("\n".join(l for l in IMAGE_APP.splitlines() if "set_prgname" not in l))
(work / "erro.txt").write_text("ModuleNotFoundError: No module named 'x'\n")
procs = [
    subprocess.Popen(
        ["/usr/bin/python3", str(work / "image_app.py"), "br.dev.jarvis.Prova30", "Prova 30", str(work / "m")],
        stderr=subprocess.DEVNULL,
    ),
    subprocess.Popen(
        ["/usr/bin/python3", str(work / "image_app.py"), "br.dev.jarvis.Prova15", "Prova 15", str(work / "m")],
        stderr=subprocess.DEVNULL,
    ),
    # an inline script without an application id: no program to name, so it is the process
    subprocess.Popen(
        [
            "/usr/bin/python3",
            "-c",
            "import gi; gi.require_version('Gtk', '4.0'); "
            "from gi.repository import GLib, Gtk; Gtk.init(); w = Gtk.Window(title='Sem nome'); "
            "w.present(); GLib.MainLoop().run()",
        ],
        stderr=subprocess.DEVNULL,
    ),
    subprocess.Popen(["gnome-text-editor", "--standalone", str(work / "erro.txt")], stderr=subprocess.DEVNULL),
]
atspi.init()
try:
    for _ in range(60):
        time.sleep(0.5)
        frames = _frames_with_apps(AppResolver())
        if len(frames) >= 4:
            break
    for f, meta in frames:
        print(
            f"frame {f.title!r}: accessible name {f.app_name!r}, accessible id {f.app_id!r} -> app {meta.id!r} ({meta.label})"
        )
finally:
    for p in procs:
        p.terminate()
