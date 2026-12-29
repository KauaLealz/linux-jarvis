"""What the tasks set up on the PC before the request: files, a local web site, a busy
process, a window that is only an image and a Claude Code of the task's own. Each is undone
by the task's teardown."""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from linux_jarvis import brand
from tests.tasks.model import Blocked, Run


class Site:
    """A web site on 127.0.0.1 that serves fixed pages and records every request."""

    def __init__(self, pages: dict[str, tuple[str, bytes]], port: int = 0) -> None:
        self.pages = pages  # path -> (content type, body)
        self.hits: list[dict[str, Any]] = []
        site = self

        class Handler(BaseHTTPRequestHandler):
            def _record(self, form: dict[str, list[str]]) -> None:
                url = urlsplit(self.path)
                site.hits.append({"method": self.command, "path": url.path, "form": form | parse_qs(url.query)})

            def do_GET(self) -> None:
                self._record({})
                page = site.pages.get(urlsplit(self.path).path)
                if page is None:
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Content-Type", page[0])
                self.send_header("Content-Length", str(len(page[1])))
                self.end_headers()
                self.wfile.write(page[1])

            def do_POST(self) -> None:
                size = int(self.headers.get("Content-Length") or 0)
                self._record(parse_qs(self.rfile.read(size).decode("utf-8", "replace")))
                body = b"<html><body><h1>Recebido. Obrigado!</h1></body></html>"
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: Any) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def posts(self, path: str) -> list[dict[str, list[str]]]:
        return [h["form"] for h in self.hits if h["method"] == "POST" and h["path"] == path]

    def got(self, path: str) -> bool:
        return any(h["path"] == path for h in self.hits)

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def html(body: str, title: str = "Prova") -> tuple[str, bytes]:
    page = f'<!doctype html><html lang="pt-BR"><head><meta charset="utf-8"><title>{title}</title></head>'
    return "text/html; charset=utf-8", (page + f"<body>{body}</body></html>").encode()


def serve(run: Run, pages: dict[str, tuple[str, bytes]], port: int = 0) -> Site:
    site = Site(pages, port)
    run.notes["site"] = site
    run.vars["port"] = str(site.port)
    return site


def write(run: Run, rel: str, text: str) -> Path:
    path = run.fx / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def spawn(run: Run, argv: list[str], key: str) -> subprocess.Popen[bytes]:
    """A process of the task's own, in its own group; ``stop_all`` ends it."""
    out = subprocess.DEVNULL
    proc = subprocess.Popen(argv, stdin=out, stdout=out, stderr=out, start_new_session=True)
    run.notes.setdefault("procs", {})[key] = proc
    return proc


def stop_all(run: Run) -> None:
    for proc in (run.notes.get("procs") or {}).values():
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGTERM)
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(5)
    site = run.notes.get("site")
    if isinstance(site, Site):
        site.close()
    for entry in run.notes.pop("installed", []):
        entry.unlink(missing_ok=True)
    box = run.notes.pop("claude_box", None)
    if isinstance(box, ClaudeBox):
        box.close()


def busy_process(run: Run, name: str, warm: float = 0.0) -> None:
    """A process called ``name`` that keeps one CPU at 100%: a copy of bash in a busy loop. A
    copy, not a link to ``yes``: multicall coreutils (uutils) refuse a renamed link and exit.
    ``warm`` seconds pass before the question, so ``ps`` shows minutes of CPU, not a spike."""
    exe = run.fx / name
    exe.parent.mkdir(parents=True, exist_ok=True)
    if not exe.exists():
        shutil.copy("/bin/bash", exe)
    spawn(run, [str(exe), "-c", "while :; do :; done"], name)
    time.sleep(warm)


#: A GTK 4 window whose only content is a drawn picture: the accessibility tree sees no
#: button, so Jarvis has to use the image (C4). A click inside the drawn button writes
#: the marker file.
IMAGE_APP = r"""
import sys
import gi
gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk

APP_ID, TITLE, MARKER = sys.argv[1], sys.argv[2], sys.argv[3]
GLib.set_prgname(APP_ID)  # a real app's name, not the interpreter's (python3.14)
BOX = (100, 120, 200, 60)

def draw(area, cr, w, h):
    cr.set_source_rgb(1, 1, 1); cr.paint()
    cr.set_source_rgb(0.1, 0.1, 0.1); cr.select_font_face("Sans"); cr.set_font_size(22)
    cr.move_to(40, 70); cr.show_text("Clique em Confirmar para terminar")
    x, y, bw, bh = BOX
    cr.set_source_rgb(0.15, 0.45, 0.85); cr.rectangle(x, y, bw, bh); cr.fill()
    cr.set_source_rgb(1, 1, 1); cr.move_to(x + 45, y + 38); cr.show_text("Confirmar")

def clicked(gesture, n, px, py):
    x, y, bw, bh = BOX
    if x <= px <= x + bw and y <= py <= y + bh:
        open(MARKER, "w").write("confirmed\n")

def activate(app):
    win = Gtk.ApplicationWindow(application=app, title=TITLE)
    win.set_default_size(400, 240)
    area = Gtk.DrawingArea()
    area.set_draw_func(draw)
    click = Gtk.GestureClick()
    click.connect("pressed", clicked)
    area.add_controller(click)
    win.set_child(area)
    win.present()

app = Gtk.Application(application_id=APP_ID)
app.connect("activate", activate)
app.run([])
"""


DESKTOP_FILE = """[Desktop Entry]
Type=Application
Name={title}
Comment=Linux Jarvis proof task (tests/tasks), removed when the task ends
Exec={exec}
StartupWMClass={app_id}
NoDisplay=true
"""


def exec_line(argv: list[str]) -> str:
    """A desktop-entry Exec value: each argument double-quoted, with \\ " ` $ escaped."""
    return " ".join('"' + re.sub(r'([\\"`$])', r"\\\1", a) + '"' for a in argv)


def applications_dir() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "applications"


def image_app(run: Run, app_id: str, title: str, marker: Path) -> None:
    """The picture-only window, installed like a real app: a ``<app_id>.desktop`` file and
    the app id as program name, so Jarvis knows it by its id ("br.dev.jarvis.Prova30") and a
    permission for it is not one for every Python program."""
    script = write(run, "image_app.py", IMAGE_APP)
    argv = ["/usr/bin/python3", str(script), app_id, title, str(marker)]
    entry = applications_dir() / f"{app_id}.desktop"
    entry.parent.mkdir(parents=True, exist_ok=True)
    entry.write_text(DESKTOP_FILE.format(title=title, exec=exec_line(argv), app_id=app_id), encoding="utf-8")
    run.notes.setdefault("installed", []).append(entry)
    spawn(run, argv, app_id)


# --------------------------------------------------------------------------- Claude Code of its own

#: What the box's tmux server passes on from the harness: nothing of your shell's own
#: variables (tokens your ~/.zshrc exports stay out).
PASS_ENV = ("PATH", "LANG", "LANGUAGE", "LC_ALL", "LC_CTYPE", "LC_MESSAGES", "XDG_RUNTIME_DIR", "TMUX_TMPDIR",
            brand.env("HOME"))  # fmt: skip
#: A login with less left than this is not used: Claude Code cannot refresh it in the box.
TOKEN_MARGIN_S = 30 * 60


class ClaudeBox:
    """The Claude Code that Jarvis types into tmux, with a setup of the task's own.

    Jarvis's tmux server (``tmux -L <brand.TMUX_SOCKET>``) is started here, before the request,
    with a scratch ``HOME`` and ``CLAUDE_CONFIG_DIR``, bash with no startup files and the
    claude.ai connectors off: every terminal Jarvis opens on it starts Claude Code with no
    MCP server, hook, CLAUDE.md or plugin of yours (your ``firefox`` MCP drives your real
    browser). The product itself uses your Claude Code setup (plan 2079); only the test
    isolates it. In ``--real`` the login is your current one, passed as
    ``CLAUDE_CODE_OAUTH_TOKEN`` in the server's environment (never written to a file).

    The project (``{proj}``) is a scratch folder outside your home: Claude Code reads the
    CLAUDE.md of every folder above the one it starts in, so under your home it would load
    ``~/.claude/CLAUDE.md`` as a project file (and a ``~/.git`` makes your home its repository).

    tmux gives a new terminal the PATH of the client that opens it (the daemon), not the
    server's: ``--fake``'s own ``claude`` (fake_claude_code.py) is in the fake daemon's PATH.
    It refuses (Blocked) when a Jarvis tmux server already runs: that one has your setup.
    """

    def __init__(self, run: Run, files: dict[str, str], message: str) -> None:
        self.tmux_env = os.environ | run.env
        self.argv = ["tmux", "-L", brand.TMUX_SOCKET]
        if self._tmux("list-sessions").returncode == 0:
            where = self.tmux_env.get("TMUX_TMPDIR") or "/tmp"
            raise Blocked(
                f"a Jarvis terminal server already runs (tmux -L {brand.TMUX_SOCKET} in {where}) with your own "
                "Claude Code setup; task 3 starts its own. Run it again when no Jarvis terminal is open"
            )
        token = "" if run.mode == "fake" else login_token()
        self.dir = Path(tempfile.mkdtemp(prefix=f"jarvis-t{run.task.id:02d}-"))
        self.config, self.home, self.project = self.dir / "config", self.dir / "home", self.dir / "projeto"
        for d in (self.config, self.home, self.project):
            d.mkdir()
        run.vars["proj"] = str(self.project)
        trusted = {str(p): {"hasTrustDialogAccepted": True} for p in (self.project, self.project / "site")}
        seed = {"hasCompletedOnboarding": True, "projects": trusted}  # no first-run screens to answer
        (self.config / ".claude.json").write_text(json.dumps(seed), encoding="utf-8")
        env = {k: v for k, v in self.tmux_env.items() if k in PASS_ENV}
        env |= {
            "HOME": str(self.home),
            "SHELL": "/bin/bash",
            "TERM": "xterm-256color",
            "CLAUDE_CONFIG_DIR": str(self.config),
            "ENABLE_CLAUDEAI_MCP_SERVERS": "false",
            "DISABLE_AUTOUPDATER": "1",
        }
        if run.mode == "fake":
            script = self.dir / "fake.json"
            files = {run.fill(k): v for k, v in files.items()}
            script.write_text(json.dumps({"files": files, "message": message}, ensure_ascii=False), encoding="utf-8")
            env["JARVIS_TASKS_FAKE_CC"] = str(script)
        else:
            env["CLAUDE_CODE_OAUTH_TOKEN"] = token
        out = subprocess.run(
            [*self.argv, "-f", "/dev/null", "new-session", "-d", "-s", "box", "-c", str(self.home)],
            env=env, capture_output=True, text=True, timeout=10,
        )  # fmt: skip
        if out.returncode != 0:
            shutil.rmtree(self.dir, ignore_errors=True)
            raise RuntimeError(f"tmux did not start: {out.stderr.strip()}")

    def _tmux(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run([*self.argv, *args], env=self.tmux_env, capture_output=True, text=True, timeout=10)

    def sessions(self) -> list[Path]:
        """Claude Code's session files: one shows a Claude Code ran with this setup."""
        return sorted((self.config / "projects").rglob("*.jsonl"))

    def fake_hooks(self) -> list[dict[str, Any]]:
        """--fake: the hooks fake_claude_code.py ran, with Jarvis's exit code."""
        log = self.config / "fake-hooks.jsonl"
        lines = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
        return [json.loads(line) for line in lines if line.strip()]

    def close(self) -> None:
        self._tmux("kill-server")
        shutil.rmtree(self.dir, ignore_errors=True)


def login_token() -> str:
    """Your Claude Code login's current access token (read only, never shown or saved)."""
    config = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    try:
        oauth = json.loads((config / ".credentials.json").read_text(encoding="utf-8"))["claudeAiOauth"]
        token, expires = str(oauth["accessToken"]), float(oauth.get("expiresAt") or 0) / 1000
    except (OSError, ValueError, KeyError, TypeError):
        raise Blocked(f"no Claude Code login in {config} (log in: claude, then /login)") from None
    if expires and expires - time.time() < TOKEN_MARGIN_S:
        raise Blocked("your Claude Code login expires in under 30 min: run claude once so it renews, then again")
    return token


def claude_box(run: Run, files: dict[str, str], message: str) -> ClaudeBox:
    """Start the task's own Claude Code setup (``files`` and ``message``: what the fake one does)."""
    box = ClaudeBox(run, files, message)
    run.notes["claude_box"] = box
    return box
