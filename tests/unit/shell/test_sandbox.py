"""The read box and the write box, with the real bwrap (plan 2021-2060, 3458-3466).

These run bwrap on this machine: read-only, no network, nothing outside a temp folder
changes. Skipped when bwrap is missing.
"""

from __future__ import annotations

import asyncio
import os
import socket
import time
from pathlib import Path

import pytest

from linux_jarvis import errors
from linux_jarvis.core.events import CancelToken
from linux_jarvis.shell import commands, sandbox

pytestmark = pytest.mark.skipif(sandbox.bwrap_path() is None, reason="bwrap is not installed")


@pytest.fixture
def home(tmp_path: Path) -> Path:
    # Under /home-like path outside /tmp would be better, but the box shows a /tmp cwd read-only too.
    h = tmp_path / "home"
    (h / ".ssh").mkdir(parents=True)
    (h / ".ssh" / "id_ed25519").write_text("PRIVATE KEY")
    (h / ".config" / "google-chrome").mkdir(parents=True)
    (h / ".config" / "google-chrome" / "Login Data").write_text("passwords")
    (h / ".local" / "share" / "keyrings").mkdir(parents=True)
    (h / ".local" / "share" / "keyrings" / "login.keyring").write_text("keyring")
    (h / ".netrc").write_text("machine x password y")
    (h / "notes.txt").write_text("hello")
    return h


async def box(command: str, home: Path, cwd: Path | None = None, timeout: float = 10) -> sandbox.Execution:
    argv = sandbox.read_box(command, cwd=cwd or home, home=home, env=os.environ)
    env = sandbox.box_env(os.environ)
    return await sandbox.execute(argv, cwd=cwd or home, timeout=timeout, cancel=CancelToken(), env=env)


async def test_read_box_reads_but_cannot_write_or_delete(home: Path, tmp_path: Path) -> None:
    res = await box("cat notes.txt", home)
    assert (res.exit_code, res.output) == (0, "hello")
    outside = Path.home() / f".jarvis-box-test-{os.getpid()}"
    for command in (f"touch {outside}", "echo x > notes.txt", "rm notes.txt", "mv notes.txt n2.txt"):
        res = await box(command, home)
        assert res.exit_code != 0, command
    assert not outside.exists()
    assert (home / "notes.txt").read_text() == "hello"


async def test_read_box_shows_a_tmp_folder_the_command_names_read_only(home: Path, tmp_path: Path) -> None:
    other = tmp_path / "other"
    other.mkdir()
    (other / "a.md").write_text("x")
    res = await box(f"find {other} -name '*.md'", home)
    assert res.output.strip() == str(other / "a.md")
    res = await box(f"touch {other}/b.md", home)
    assert res.exit_code != 0 and not (other / "b.md").exists()
    assert sandbox.tmp_folders_named("ls /tmp/../etc /tmp/*.md 'x/tmp/y' ~/tmp/z") == []


async def test_read_box_has_no_network(home: Path) -> None:
    res = await box("exec 3<>/dev/tcp/1.1.1.1/53 && echo connected", home)
    assert res.exit_code != 0 and "connected" not in res.output
    res = await box("cat /sys/class/net/*/operstate 2>/dev/null; ls /sys/class/net", home)
    assert res.output.split() == ["unknown", "lo"] or "lo" in res.output.split()


async def test_read_box_hides_secrets(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_secret")
    monkeypatch.setenv("SSH_AUTH_SOCK", "/run/user/1000/ssh")
    res = await box(
        "ls -A .ssh .config/google-chrome .local/share/keyrings; cat .netrc; "
        'echo "t=$GITHUB_TOKEN s=$SSH_AUTH_SOCK d=$DBUS_SESSION_BUS_ADDRESS"',
        home,
    )
    assert res.exit_code == 0, res.output
    assert "PRIVATE" not in res.output and "Login Data" not in res.output and "login.keyring" not in res.output
    assert "password" not in res.output
    assert "t= s= d=" in res.output


async def test_read_box_hides_run_so_sockets_fail(home: Path) -> None:
    runtime = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"))
    if not runtime.is_relative_to("/run") or not os.access(runtime, os.W_OK):
        pytest.skip("no writable runtime dir under /run")
    path = runtime / f"jarvis-box-test-{os.getpid()}.sock"
    srv = socket.socket(socket.AF_UNIX)
    srv.bind(str(path))
    srv.listen(1)
    try:
        probe = (
            f"python3 -c \"import socket; s=socket.socket(socket.AF_UNIX); s.connect('{path}'); print('CONNECTED')\""
        )
        res = await box(probe, home)
        assert res.exit_code != 0 and "CONNECTED\n" not in res.output and "FileNotFoundError" in res.output
        res = await box(f"ls {runtime}", home)
        assert path.name not in res.output and "bus" not in res.output.split()
    finally:
        srv.close()
        path.unlink()


async def test_read_box_sees_only_its_own_processes(home: Path) -> None:
    res = await box("ls /proc | grep -c '^[0-9]'", home)
    assert int(res.output.strip()) < 5


async def test_system_query_pipe_sees_every_process(home: Path) -> None:
    rest = sandbox.read_box("wc -l", cwd=home, home=home, env=os.environ)
    res = await sandbox.execute_pipe(["ps", "-e"], rest, cwd=home, timeout=10, cancel=CancelToken())
    assert res.exit_code == 0 and int(res.output.strip()) > 20


async def test_write_box_protects_autorun_files(home: Path) -> None:
    (home / ".bashrc").write_text("# rc")
    config = home / ".config" / "jarvis"
    config.mkdir(parents=True)
    (config / "apps.toml").write_text("x")
    protected = commands.autorun_paths(home, config)
    for command in ("echo evil >> ~/.bashrc", "mv ~/.bashrc ~/b", "rm ~/.bashrc", "rm .config/jarvis/apps.toml"):
        argv = sandbox.write_box(command.replace("~", str(home)), cwd=home, protected=protected)
        res = await sandbox.execute(argv, cwd=home, timeout=10, cancel=CancelToken())
        assert res.exit_code != 0, command
    assert (home / ".bashrc").read_text() == "# rc"
    assert (config / "apps.toml").read_text() == "x"
    # A folder that did not exist cannot be created with a file inside.
    argv = sandbox.write_box(f"echo x > {home}/.config/autostart/evil.desktop", cwd=home, protected=protected)
    res = await sandbox.execute(argv, cwd=home, timeout=10, cancel=CancelToken())
    assert res.exit_code != 0 and not (home / ".config" / "autostart" / "evil.desktop").exists()
    # An ordinary file is written.
    argv = sandbox.write_box("echo ok > plain.txt", cwd=home, protected=protected)
    res = await sandbox.execute(argv, cwd=home, timeout=10, cancel=CancelToken())
    assert res.exit_code == 0 and (home / "plain.txt").read_text() == "ok\n"


async def test_timeout_and_cancel_kill_the_whole_group(home: Path) -> None:
    started = time.monotonic()
    res = await box("sleep 30 & sleep 30; wait", home, timeout=0.5)
    assert res.timed_out and res.exit_code is None and time.monotonic() - started < 4
    token = CancelToken()
    argv = sandbox.read_box("sleep 30", cwd=home, home=home, env=os.environ)
    task = asyncio.ensure_future(sandbox.execute(argv, cwd=home, timeout=30, cancel=token))
    await asyncio.sleep(0.3)
    token.cancel("stop")
    res = await asyncio.wait_for(task, 5)
    assert res.cancelled and res.exit_code is None


async def test_output_is_capped(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sandbox, "MAX_CAPTURE", 1000)
    res = await box("head -c 5000 /dev/zero | tr '\\0' x", home)
    assert res.output.startswith("x" * 1000) and "4000 more characters" in res.output


async def test_missing_command_is_an_error_with_a_fix(home: Path) -> None:
    from linux_jarvis import errors

    with pytest.raises(errors.JarvisError) as exc:
        await sandbox.execute(["no-such-command-xyz"], cwd=home, timeout=1, cancel=CancelToken())
    assert exc.value.fix


def _probe(path: Path) -> str:
    return f"python3 -c \"import socket; s=socket.socket(socket.AF_UNIX); s.connect('{path}'); print('CONNECTED')\""


async def test_read_box_refuses_a_cwd_under_run(home: Path) -> None:
    runtime = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"))
    with pytest.raises(errors.JarvisError) as exc:
        sandbox.read_box("true", cwd=runtime, home=home, env=os.environ)
    assert exc.value.code == "shell_cwd_run" and exc.value.fix


@pytest.mark.parametrize("where", ["cwd", "tmp"])
async def test_read_box_covers_sockets_under_a_tmp_cwd(home: Path, tmp_path: Path, where: str) -> None:
    """A socket in the folder the box shows again (or in all of /tmp) does not answer."""
    path = home / "sub" / "app.sock"
    path.parent.mkdir()
    srv = socket.socket(socket.AF_UNIX)
    srv.bind(str(path))
    srv.listen(1)
    cwd = home if where == "cwd" else Path("/tmp")
    try:
        res = await box(_probe(path), home, cwd=cwd)
        assert res.exit_code != 0 and "CONNECTED\n" not in res.output, res.output
        res = await box("cat notes.txt", home)
        assert res.output == "hello"
        x0 = Path("/tmp/.X11-unix/X0")
        if where == "tmp" and x0.exists():  # noqa: ASYNC240 - test
            res = await box(_probe(x0), home, cwd=cwd)
            assert "CONNECTED\n" not in res.output
    finally:
        srv.close()
        path.unlink()


def test_visible_sockets_skips_hidden_and_resolves_links(tmp_path: Path) -> None:
    sock = tmp_path / "s"
    srv = socket.socket(socket.AF_UNIX)
    srv.bind(str(sock))
    try:
        table = tmp_path / "unix"
        table.write_text(
            "Num RefCount Protocol Flags Type St Inode Path\n"
            f"0: 00000002 00000000 00010000 0001 01 1 {sock}\n"
            "0: 00000002 00000000 00010000 0001 01 2 @abstract\n"
            "0: 00000002 00000000 00010000 0001 01 3 /run/user/1000/bus\n"
            "0: 00000002 00000000 00010000 0001 01 4\n"
        )
        assert sandbox.visible_sockets(tmp_path, table) == [str(sock)]
        assert sandbox.visible_sockets(Path.home(), table) == []  # under /tmp, outside cwd
    finally:
        srv.close()


async def test_read_box_hides_flatpak_password_manager(home: Path) -> None:
    vault = home / ".var" / "app" / "com.bitwarden.desktop" / "config" / "Bitwarden"
    vault.mkdir(parents=True)
    (vault / "data.json").write_text('{"encrypted": "x"}')
    res = await box("ls -A ~/.var/app/com.bitwarden.desktop | wc -l".replace("~", str(home)), home)
    assert res.output.strip() == "0"


async def test_write_box_can_use_the_devices(home: Path) -> None:
    """Acceptance task 12: LibreOffice reads /dev/urandom, and ``2>/dev/null`` is common."""
    argv = sandbox.write_box("echo hi 2>/dev/null > x.txt && head -c 8 /dev/urandom | wc -c", cwd=home, protected=[])
    res = await sandbox.execute(argv, cwd=home, timeout=10, cancel=CancelToken())
    assert res.exit_code == 0, res.output
    assert res.output.strip() == "8" and (home / "x.txt").read_text() == "hi\n"


async def test_cancel_stops_the_write_box_command_and_its_children(home: Path) -> None:
    """Acceptance task 17 (plan 1662): after the stop, the loop writes nothing more."""
    out = home / "lista"
    out.mkdir()
    loop = f"for i in $(seq 1 30); do echo $i > {out}/$i.txt; sleep 0.2; done"
    token = CancelToken()
    argv = sandbox.write_box(loop, cwd=home, protected=[])
    task = asyncio.ensure_future(sandbox.execute(argv, cwd=home, timeout=30, cancel=token))
    while not any(out.iterdir()):  # noqa: ASYNC110 - polls the file system
        await asyncio.sleep(0.05)
    token.cancel("stop")
    res = await asyncio.wait_for(task, 5)
    at_stop = len(list(out.iterdir()))
    await asyncio.sleep(1.0)
    assert res.cancelled and len(list(out.iterdir())) == at_stop
