"""A fake ``rbw``, ``wl-copy`` and ``wl-paste`` on a private PATH. No real vault, no real clipboard."""

from __future__ import annotations

import json
import os
import stat
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

#: A 32-character password, like the plan's login test (plan 3470).
PASSWORD = "Xq7#vR2!mL9@tZ4$wK8%nB3^hJ6&pD1*"
assert len(PASSWORD) == 32

FAKE_RBW = r"""
import json, os, secrets, string, sys
db_path = os.environ["FAKE_RBW_DB"]
with open(db_path) as f:
    db = json.load(f)
with open(os.environ["FAKE_RBW_LOG"], "a") as f:
    f.write(json.dumps(sys.argv[1:]) + "\n")

def save():
    with open(db_path, "w") as f:
        json.dump(db, f)

def need_unlock():
    if db["unlocked"]:
        return
    if os.environ.get("FAKE_RBW_PINENTRY") == "ok":
        db["unlocked"] = True
        save()
        return
    sys.stderr.write("rbw get: failed to unlock database: pinentry cancelled\n")
    sys.exit(1)

args = sys.argv[1:]
cmd = args[0] if args else ""

def positionals(rest):
    # clap-like: "--uri U" options anywhere before "--"; everything after "--" is a value
    uris, values = [], []
    while rest:
        a = rest.pop(0)
        if a == "--":
            values += rest
            break
        if a == "--uri":
            uris.append(rest.pop(0))
        elif a.startswith("--uri="):
            uris.append(a[6:])
        elif a.startswith("-"):
            sys.stderr.write("unexpected argument %r\n" % a); sys.exit(2)
        else:
            values.append(a)
    return uris, values

if cmd == "--version":
    print(db.get("version", "rbw 1.15.0"))
elif cmd == "unlocked":
    sys.exit(0 if db["unlocked"] else 1)
elif cmd == "list" and args[1:] == ["--raw"]:
    need_unlock()
    out = [{k: e.get(k) for k in ("id", "name", "user", "folder", "uris", "type")} for e in db["entries"]]
    print(json.dumps(out, indent=2))
elif cmd == "get":
    need_unlock()
    _, values = positionals(args[1:])
    e = next((e for e in db["entries"] if e["id"] == values[0]), None)
    if e is None:
        sys.stderr.write("rbw get: couldn't find entry for '%s'\n" % values[0])
        sys.exit(1)
    print(e["password"])
elif cmd == "generate":
    uris, values = positionals(args[1:])
    n = int(values[0])
    rest = values[1:]
    pw = "".join(secrets.choice(string.ascii_letters + string.digits + "!@#$%^&*") for _ in range(n))
    print(pw)
    if rest:
        need_unlock()
        db["entries"].append({"id": "gen-%d" % len(db["entries"]), "name": rest[0],
                              "user": rest[1] if len(rest) > 1 else None, "uris": uris,
                              "type": "Login", "password": pw})
        save()
elif cmd == "add":
    need_unlock()
    uris, rest = positionals(args[1:])
    pw = sys.stdin.readline().rstrip("\n")
    db["entries"].append({"id": "add-%d" % len(db["entries"]), "name": rest[0],
                          "user": rest[1] if len(rest) > 1 else None, "uris": uris,
                          "type": "Login", "password": pw})
    save()
elif cmd == "config" and args[1:] == ["show"]:
    print(json.dumps({"email": "x@example.com", "lock_timeout": db.get("lock_timeout", 3600)}))
elif cmd == "config" and args[1:3] == ["set", "lock_timeout"]:
    db["lock_timeout"] = int(args[3]); save()
else:
    sys.stderr.write("unknown command %r\n" % args)
    sys.exit(2)
"""

FAKE_WL_COPY = r"""
import os, signal, sys, time
log = os.environ["FAKE_CLIP_LOG"]
def note(text):
    with open(log, "a") as f:
        f.write(text + "\n")
if "--clear" in sys.argv:
    note("CLEAR")
    sys.exit(0)
data = sys.stdin.buffer.read()
with open(os.environ["FAKE_CLIP_FILE"], "wb") as f:
    f.write(data)
note("COPY")
signal.signal(signal.SIGTERM, lambda *a: (note("TERM"), sys.exit(0)))
taken = float(os.environ.get("FAKE_CLIP_TAKEN_AFTER", "0") or 0)
end = time.time() + (taken if taken else 600)
while time.time() < end:
    time.sleep(0.02)
note("TAKEN")
"""

FAKE_WL_PASTE = r"""
import os, sys
try:
    with open(os.environ["FAKE_CLIP_FILE"], "rb") as f:
        data = f.read()
except FileNotFoundError:
    data = b""
if not data:
    sys.stderr.write("Nothing is copied\n")
    sys.exit(1)
sys.stdout.buffer.write(data)
"""


def _script(path: Path, body: str) -> None:
    path.write_text(f"#!{sys.executable} -I\n{body}")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


@dataclass
class FakeEnv:
    root: Path
    env: dict[str, str]
    db_path: Path
    log_path: Path
    clip_file: Path
    clip_log: Path

    def db(self) -> dict:
        return json.loads(self.db_path.read_text())

    def write_db(self, data: dict) -> None:
        self.db_path.write_text(json.dumps(data))

    def argv_log(self) -> str:
        return self.log_path.read_text() if self.log_path.exists() else ""

    def clip_events(self) -> list[str]:
        return self.clip_log.read_text().split() if self.clip_log.exists() else []


def default_db() -> dict:
    return {
        "unlocked": True,
        "lock_timeout": 3600,
        "entries": [
            {
                "id": "id-gmail",
                "name": "Gmail - work",
                "user": "ana@example.com",
                "uris": ["https://mail.google.com/"],
                "type": "Login",
                "password": PASSWORD,
            },
            {
                "id": "id-google",
                "name": "Google",
                "user": "ana",
                "uris": ["https://google.com"],
                "type": "Login",
                "password": "other-password-123",
            },
            {
                "id": "id-bank",
                "name": "Bank",
                "user": "ana",
                "uris": ["https://bank.example.com.br/login"],
                "type": "Login",
                "password": "bank-pass-9876",
            },
            {
                "id": "id-note",
                "name": "Note for mail",
                "user": None,
                "uris": ["https://mail.google.com/"],
                "type": "Note",
                "password": None,
            },
        ],
    }


@pytest.fixture
def fake(tmp_path: Path) -> FakeEnv:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    _script(bindir / "rbw", FAKE_RBW)
    _script(bindir / "wl-copy", FAKE_WL_COPY)
    _script(bindir / "wl-paste", FAKE_WL_PASTE)
    env = {
        "PATH": f"{bindir}:/usr/bin:/bin",
        "HOME": str(tmp_path),
        "WAYLAND_DISPLAY": "fake-wayland-0",
        "FAKE_RBW_DB": str(tmp_path / "db.json"),
        "FAKE_RBW_LOG": str(tmp_path / "argv.log"),
        "FAKE_CLIP_FILE": str(tmp_path / "clip.bin"),
        "FAKE_CLIP_LOG": str(tmp_path / "clip.log"),
    }
    fe = FakeEnv(
        tmp_path,
        env,
        tmp_path / "db.json",
        tmp_path / "argv.log",
        tmp_path / "clip.bin",
        tmp_path / "clip.log",
    )
    fe.write_db(default_db())
    assert os.access(bindir / "rbw", os.X_OK)
    return fe
