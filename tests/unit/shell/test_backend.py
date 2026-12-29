"""ShellImpl.run end to end: box choice, undo payloads and the after-check (C1, C6).

gsettings is a fake script on PATH (it stores values in a file): no real setting changes.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from linux_jarvis import errors, tools
from linux_jarvis.core.events import CancelToken, EventBus
from linux_jarvis.paths import Paths
from linux_jarvis.policy.types import Category, Origin, RequestContext, StubPolicy
from linux_jarvis.shell import sandbox
from linux_jarvis.shell.api import TerminalState
from linux_jarvis.shell.service import ShellImpl
from linux_jarvis.shell.terminal import DryLauncher, Terminal, TerminalManager, Tmux
from linux_jarvis.tools import runtime
from tests import fakes

pytestmark = pytest.mark.skipif(sandbox.bwrap_path() is None, reason="bwrap is not installed")

FAKE_GSETTINGS = """#!/bin/sh
store="$FAKE_GSETTINGS_STORE"
key="$2 $3"
case "$1" in
  get) v=$(grep -F "$key=" "$store" | tail -1 | cut -d= -f2-); echo "${v:-'default'}" ;;
  set) echo "$key=$4" >> "$store" ;;
  *) exit 1 ;;
esac
"""


@pytest.fixture
def home(tmp_path: Path) -> Path:
    h = tmp_path / "home"
    (h / "docs").mkdir(parents=True)
    (h / "docs" / "a.txt").write_text("old")
    return h


@pytest.fixture
def impl(jpaths: Paths, home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ShellImpl:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "gsettings"
    fake.write_text(FAKE_GSETTINGS)
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_GSETTINGS_STORE", str(tmp_path / "store"))
    (tmp_path / "store").write_text("")
    terminals = TerminalManager(Tmux("jarvis-test-none"), DryLauncher(), lambda e: None)
    return ShellImpl(jpaths, terminals, home=home)


async def run(impl: ShellImpl, command: str, *, changes: bool, cwd: str) -> tuple:
    plan = impl.classify(command, changes=changes, cwd=cwd)
    out = await impl.run(plan, cwd=cwd, timeout=10, cancel=CancelToken())
    return plan, out


async def test_change_a_setting_and_undo(impl: ShellImpl, home: Path) -> None:
    cmd = "gsettings set org.gnome.desktop.interface color-scheme 'prefer-dark'"
    plan, out = await run(impl, cmd, changes=True, cwd=str(home))
    assert plan.category == Category.SEND_CHANGE and not plan.sandboxed
    assert out.exit_code == 0
    assert "check: org.gnome.desktop.interface color-scheme is now prefer-dark (was 'default')" in out.output
    assert out.undo == {
        "steps": [{"gsettings": "org.gnome.desktop.interface color-scheme", "value": "'default'"}],
        "complete": True,
    }
    # Undo = set the old value back (what policy's jarvis undo runs).
    undo_cmd = "gsettings set org.gnome.desktop.interface color-scheme 'default'"
    _, back = await run(impl, undo_cmd, changes=True, cwd=str(home))
    assert back.output == "check: org.gnome.desktop.interface color-scheme is now default (was prefer-dark)"


FAKE_DCONF = """#!/bin/sh
store="$FAKE_GSETTINGS_STORE"
case "$1" in
  read) grep -F "$2=" "$store" | tail -1 | cut -d= -f2- ;;
  write) echo "$2=$3" >> "$store" ;;
  reset) echo "$2=" >> "$store" ;;
  *) exit 1 ;;
esac
"""


async def test_dconf_write_keeps_the_old_value_and_undo_puts_it_back(
    impl: ShellImpl, home: Path, tmp_path: Path
) -> None:
    """P7/C1: a setting changed with dconf (not only gsettings) goes back to what it was."""
    fake = tmp_path / "bin" / "dconf"
    fake.write_text(FAKE_DCONF)
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    key = "/org/gnome/desktop/interface/color-scheme"
    (tmp_path / "store").write_text(f"{key}='default'\n")
    plan, out = await run(impl, f"dconf write {key} \"'prefer-dark'\"", changes=True, cwd=str(home))
    assert plan.category == Category.SEND_CHANGE and out.exit_code == 0
    assert f"check: dconf {key} is now 'prefer-dark' (was 'default')" in out.output
    (step,) = out.undo["steps"]
    assert step["setting"] == f"dconf {key}" and step["value"] == "'default'"
    # Undo = the step's command, run like any other (what policy's jarvis undo runs).
    _, back = await run(impl, step["command"], changes=True, cwd=str(home))
    assert back.exit_code == 0
    assert f"check: dconf {key} is now 'default' (was 'prefer-dark')" in back.output


@pytest.mark.parametrize(
    ("command", "query", "old", "undo"),
    [
        ("powerprofilesctl set performance", ["powerprofilesctl", "get"], "balanced",
         "powerprofilesctl set balanced"),
        ("xdg-settings set default-web-browser firefox.desktop", ["xdg-settings", "get", "default-web-browser"],
         "google-chrome.desktop", "xdg-settings set default-web-browser google-chrome.desktop"),
        ("xdg-mime default org.gnome.Evince.desktop application/pdf",
         ["xdg-mime", "query", "default", "application/pdf"], "okular.desktop",
         "xdg-mime default okular.desktop application/pdf"),
        ("pactl set-default-sink foo", ["pactl", "get-default-sink"], "bar", "pactl set-default-sink bar"),
        ("pactl set-sink-mute @DEFAULT_SINK@ toggle", ["pactl", "get-sink-mute", "@DEFAULT_SINK@"], "Mute: no",
         "pactl set-sink-mute @DEFAULT_SINK@ no"),
        ("pactl set-sink-volume @DEFAULT_SINK@ -5%", ["pactl", "get-sink-volume", "@DEFAULT_SINK@"],
         "Volume: front-left: 26214 /  40% / -23.88 dB,   front-right: 32768 /  50% / -18.06 dB\n   balance 0.10",
         "pactl set-sink-volume @DEFAULT_SINK@ 26214 32768"),
        ("nmcli radio wifi off", ["nmcli", "radio", "wifi"], "enabled", "nmcli radio wifi on"),
        ("dconf reset /org/x/y", ["dconf", "read", "/org/x/y"], "", "dconf reset /org/x/y"),
    ],
)  # fmt: skip
def test_settings_commands_know_how_to_go_back(command: str, query: list[str], old: str, undo: str) -> None:
    from linux_jarvis.shell import effects

    ((q, restore, _),) = effects.setting_queries(command.split())
    assert (q, restore(old)) == (query, undo)


def test_settings_without_a_way_back_say_so() -> None:
    from linux_jarvis.shell import effects

    assert effects.setting_queries(["dconf", "reset", "-f", "/org/x/"]) == []
    radios = effects.setting_queries(["nmcli", "radio", "all", "off"])
    assert [q for q, _, _ in radios] == [["nmcli", "radio", "wifi"], ["nmcli", "radio", "wwan"]]


async def test_overwrite_keeps_a_copy(impl: ShellImpl, home: Path, jpaths: Paths) -> None:
    _, out = await run(impl, "echo new > a.txt", changes=True, cwd=str(home / "docs"))
    assert out.exit_code == 0 and (home / "docs" / "a.txt").read_text() == "new\n"
    (step,) = out.undo["steps"]
    assert step["to"] == str(home / "docs" / "a.txt")
    copy = Path(step["restore"])
    assert copy.is_relative_to(jpaths.undo_dir)
    assert copy.read_text() == "old"  # noqa: ASYNC240 - test


async def test_sed_in_place_keeps_a_copy(impl: ShellImpl, home: Path) -> None:
    _, out = await run(impl, "sed -i 's/old/new/' a.txt", changes=True, cwd=str(home / "docs"))
    assert out.exit_code == 0 and (home / "docs" / "a.txt").read_text() == "new"
    (step,) = out.undo["steps"]
    assert step["to"] == str(home / "docs" / "a.txt") and Path(step["restore"]).read_text() == "old"  # noqa: ASYNC240 - test


def test_sed_in_place_files() -> None:
    from linux_jarvis.shell import commands, effects

    def files(line: str) -> list[str]:
        return [w.text for w in effects.sed_in_place_files(commands.parse(line).segments[0].words[1:])]

    assert files("sed -i 's/a/b/' f g") == ["f", "g"]
    assert files("sed -Ei.bak -e s/a/b/ -e s/c/d/ f") == ["f"]
    assert files("sed --in-place --expression=s/a/b/ f") == ["f"]
    assert files("sed -n 's/a/b/p' f") == []  # not in place: nothing changes


async def test_new_files_undo_to_trash_and_moves_go_back(impl: ShellImpl, home: Path) -> None:
    _, out = await run(impl, "mkdir new && mv a.txt new/", changes=True, cwd=str(home / "docs"))
    assert out.exit_code == 0
    assert out.undo["steps"] == [
        {"move": str(home / "docs" / "new" / "a.txt"), "to": str(home / "docs" / "a.txt")},
        {"trash": str(home / "docs" / "new")},
    ]
    assert f"check: {home / 'docs' / 'a.txt'} is gone" in out.output


async def test_failed_command_keeps_only_what_happened(impl: ShellImpl, home: Path) -> None:
    _, out = await run(impl, "mkdir made && mkdir /proc/nope/x", changes=True, cwd=str(home / "docs"))
    assert out.exit_code != 0
    assert out.undo == {"steps": [{"trash": str(home / "docs" / "made")}], "complete": False}


async def test_read_box_hint_when_it_tried_to_write(impl: ShellImpl, home: Path) -> None:
    _, out = await run(impl, "touch b.txt", changes=False, cwd=str(home / "docs"))
    assert out.exit_code != 0 and "changes=true" in out.output and not (home / "docs" / "b.txt").exists()


async def test_system_query_runs_outside(impl: ShellImpl, home: Path) -> None:
    plan, out = await run(impl, "gsettings get org.gnome.desktop.interface color-scheme", changes=False, cwd="")
    assert not plan.sandboxed and out.output.strip() == "'default'"


async def test_a_list_with_system_queries_sees_every_process(impl: ShellImpl, home: Path) -> None:
    """Acceptance task 2: the box's own pid namespace showed an idle PC."""
    plan, out = await run(impl, "uptime >/dev/null; echo ==; ps -e | wc -l", changes=False, cwd=str(home))
    assert plan.sandboxed and out.exit_code == 0
    head, count = out.output.split()  # uptime's output went to /dev/null in the box
    assert head == "==" and int(count) > 20
    _, out = await run(impl, "false && ps -e || echo skipped; ps -e | wc -l", changes=False, cwd=str(home))
    lines = out.output.split()
    assert lines[0] == "skipped" and int(lines[1]) > 20 and out.exit_code == 0
    _, out = await run(impl, "ps -e | wc -l; false", changes=False, cwd=str(home))
    assert out.exit_code == 1  # the last part's status, as in bash


async def test_grep_that_skipped_its_start_folder_gets_a_hint(impl: ShellImpl, home: Path) -> None:
    """Acceptance task 1: ``--exclude-dir='.*'`` also skips ``.``, so the search found nothing."""
    (home / "docs" / "notas").mkdir()
    (home / "docs" / "notas" / "cozinha.txt").write_text("bolo de fubá com goiabada")
    _, out = await run(impl, "grep -rl 'fubá' . --exclude-dir='.*'", changes=False, cwd=str(home / "docs"))
    assert out.exit_code == 1 and "--exclude-dir='.?*'" in out.output
    _, out = await run(impl, "grep -rl 'fubá' . --exclude-dir='.?*'", changes=False, cwd=str(home / "docs"))
    assert out.exit_code == 0 and "notas/cozinha.txt" in out.output
    # A later part that succeeds must not hide it (acceptance-2: the line ended with find).
    line = "grep -rliI -e 'fub[aá]' --exclude-dir='.*' . 2>/dev/null | head -20; echo ---; find . -name '*.txt'"
    _, out = await run(impl, line, changes=False, cwd=str(home / "docs"))
    assert out.exit_code == 0 and "--exclude-dir='.?*'" in out.output


async def test_the_after_check_and_undo_follow_a_leading_cd(impl: ShellImpl, home: Path) -> None:
    """Acceptance-2: ``cd t12r; echo hi > x.txt`` reported ``~/x.txt does NOT exist``."""
    (home / "t12r").mkdir()
    (home / "t12r" / "y.txt").write_text("old y")
    _, out = await run(impl, f"cd {home}/t12r; echo hi > x.txt && echo new > y.txt", changes=True, cwd=str(home))
    assert out.exit_code == 0
    assert f"check: {home / 't12r' / 'x.txt'} exists" in out.output
    assert f"check: {home / 't12r' / 'y.txt'} exists" in out.output
    restore, trash = out.undo["steps"]
    assert trash == {"trash": str(home / "t12r" / "x.txt")}
    assert restore["to"] == str(home / "t12r" / "y.txt") and Path(restore["restore"]).read_text() == "old y"  # noqa: ASYNC240 - test
    # A folder known only when the line runs: no guess about where the file went.
    _, out = await run(impl, f"d={home}/t12r; cd $d && echo hi > z.txt", changes=True, cwd=str(home))
    assert out.exit_code == 0 and (home / "t12r" / "z.txt").exists()
    assert "exist" not in out.output and out.undo is None


async def test_a_command_that_exits_non_zero_is_logged_as_failed(impl: ShellImpl, jpaths: Paths, home: Path) -> None:
    backends = fakes.fake_backends()
    backends.register("shell", impl)
    policy = StubPolicy(allow={Category.READ})
    host = fakes.Host(paths=jpaths, backends=backends, bus=EventBus(), policy=policy)
    host.request = RequestContext(origin=Origin.CLI, turn_id=1)
    runtime.install(host)
    try:
        res = await tools.call("run", {"command": "ls nope", "cwd": str(home)})
        assert not res.ok and "code 2" in res.reason and res.text.startswith("exit: 2")
        assert policy.records[-1][2] is not None and policy.records[-1][2].ok is False
        res = await tools.call("run", {"command": "ls", "cwd": str(home)})
        assert res.ok and policy.records[-1][2] is not None and policy.records[-1][2].ok is True
    finally:
        runtime.install(None)


async def test_missing_folder_says_how_to_fix(impl: ShellImpl) -> None:
    from linux_jarvis import errors

    plan = impl.classify("ls", changes=False, cwd="/nope/x")
    with pytest.raises(errors.JarvisError) as exc:
        await impl.run(plan, cwd="/nope/x", timeout=5, cancel=CancelToken())
    assert "does not exist" in exc.value.what and exc.value.fix


async def test_tee_keeps_a_copy_and_checks(impl: ShellImpl, home: Path) -> None:
    plan, out = await run(impl, "tee a.txt", changes=True, cwd=str(home / "docs"))  # empties a.txt
    assert plan.category == Category.EDIT and out.exit_code == 0
    (step,) = out.undo["steps"]
    assert Path(step["restore"]).read_text() == "old"  # noqa: ASYNC240 - test
    assert f"check: {home / 'docs' / 'a.txt'} exists" in out.output


@pytest.mark.parametrize("existing", [True, False])
async def test_policy_state_is_read_only(impl: ShellImpl, jpaths: Paths, home: Path, existing: bool) -> None:
    """policy request: policy.apps.read_only_paths (config dir and $state/policy) stay read-only."""
    state = jpaths.state_dir / "policy"
    if existing:
        state.mkdir(parents=True)
        (state / "applied.toml").write_text("x")
    elif state.exists():
        state.rmdir()
    target = state / "applied.toml"
    plan, out = await run(impl, f"echo evil > {target}", changes=True, cwd=str(home / "docs"))
    assert plan.category == Category.SENSITIVE and str(target) in plan.touches
    assert out.exit_code != 0
    assert target.read_text() == "x" if existing else not target.exists()


@pytest.mark.parametrize("state", [TerminalState.ASKING, TerminalState.RUNNING])
async def test_nothing_is_typed_into_a_busy_claude_terminal(impl: ShellImpl, home: Path, state) -> None:
    """D2: Enter in Claude Code's permission dialog would approve it."""
    impl.terminals.terminals["t1"] = Terminal("t1", str(home), state=state, claude=True, hook_state=state)
    with pytest.raises(errors.JarvisError) as exc:
        await impl.terminal("send", id="t1", command="mkdir a", cwd=None, cancel=CancelToken())
    assert exc.value.code == "shell_cc_busy" and exc.value.fix


async def test_terminal_changes_ask_first(impl: ShellImpl, jpaths: Paths, home: Path) -> None:
    """No write box in a terminal: an edit there is sensitive, a read stays a read."""
    backends = fakes.fake_backends()
    backends.register("shell", impl)
    policy = StubPolicy(allow={Category.READ, Category.OPEN, Category.EDIT})
    host = fakes.Host(paths=jpaths, backends=backends, bus=EventBus(), policy=policy)
    host.request = RequestContext(origin=Origin.CLI, turn_id=1)
    runtime.install(host)
    try:
        res = await tools.call("terminal", {"action": "open", "command": "echo x > notes.txt", "cwd": str(home)})
        assert not res.ok and policy.calls[-1].category == Category.SENSITIVE
        assert not (home / "notes.txt").exists()
    finally:
        runtime.install(None)


async def test_no_process_in_the_read_box_holds_a_secret(
    impl: ShellImpl, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``ps e`` in the box shows bwrap's own pid 1 too: it must start without secrets."""
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_secret")
    command = "ps auxeww | grep -c 'ghp_secre[t]'; tr '\\0' '\\n' < /proc/1/environ | grep -c GITHUB_TOKEN"
    _, out = await run(impl, command, changes=False, cwd=str(home))
    assert out.output.split() == ["0", "0"], out.output


async def test_gsettings_reset_recursively_undoes_only_the_keys_it_changed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from linux_jarvis.shell import effects

    tree = ["s.a k1 'x'\ns.a k2 true", "s.a k1 'default'\ns.a k2 true"]  # before, after

    async def capture(argv: list[str], *, timeout: float = 3.0) -> tuple[int, str]:
        assert argv == ["gsettings", "list-recursively", "s.a"]
        return 0, tree.pop(0)

    monkeypatch.setattr(sandbox, "capture", capture)
    prep = await effects.prepare("gsettings reset-recursively s.a", cwd=tmp_path, home=tmp_path, undo_root=tmp_path)
    assert await effects.check(prep) == ["1 keys of s.a changed"]
    assert prep.undo(True) == {"steps": [{"gsettings": "s.a k1", "value": "'x'"}], "complete": True}


async def test_claude_in_a_terminal_cannot_read_secret_folders_without_a_yes(
    impl: ShellImpl, jpaths: Paths, home: Path
) -> None:
    """Claude Code reads its folder without asking: ~/.ssh is the user's call, and a launch
    typed into an open terminal (whose folder classify never saw) asks."""
    (home / ".ssh").mkdir()
    backends = fakes.fake_backends()
    backends.register("shell", impl)
    policy = StubPolicy(allow={Category.READ, Category.OPEN, Category.EDIT})
    host = fakes.Host(paths=jpaths, backends=backends, bus=EventBus(), policy=policy)
    host.request = RequestContext(origin=Origin.CLI, turn_id=1)
    runtime.install(host)
    try:
        args = {"action": "open", "command": "claude 'print id_rsa'", "cwd": str(home / ".ssh")}
        assert not (await tools.call("terminal", args)).ok
        assert policy.calls[-1].category == Category.USER_ONLY
        args = {"action": "send", "id": "t1", "command": "claude 'print id_rsa'", "cwd": str(home / "docs")}
        assert not (await tools.call("terminal", args)).ok
        assert policy.calls[-1].category == Category.SENSITIVE
        args = {"action": "open", "command": "claude 'add a login page'", "cwd": str(home / "docs")}
        assert impl.classify(args["command"], changes=True, cwd=args["cwd"]).category == Category.OPEN
    finally:
        runtime.install(None)


class PlainText:
    """A secret filter with nothing to hide."""

    def redact(self, text: str) -> str:
        return text


async def test_a_timed_out_read_keeps_what_it_found_and_says_what_to_try(
    impl: ShellImpl, jpaths: Paths, home: Path
) -> None:
    # acceptance-3, task 1: a cold-cache grep over ~ hit the time limit and came back empty.
    backends = fakes.fake_backends()
    backends.register("shell", impl)
    backends.register("secrets", PlainText())
    host = fakes.Host(paths=jpaths, backends=backends, bus=EventBus(), policy=StubPolicy(allow={Category.READ}))
    host.request = RequestContext(origin=Origin.CLI, turn_id=1)
    runtime.install(host)
    try:
        res = await tools.call("run", {"command": "echo docs/a.txt; sleep 5", "cwd": str(home), "timeout": 1})
        assert not res.ok and "over 1 s" in res.reason
        assert "docs/a.txt" in res.text
        assert "--exclude-dir" in res.next and "timeout=120, up to 600" in res.next
        # acceptance-4: the hidden-folder exclude cut 144 s to 29 s, so it leads the advice
        assert res.next.index("--exclude-dir='.?*'") < res.next.index("timeout=120")
        res = await tools.call("run", {"command": "sleep 5", "cwd": str(home), "timeout": 1})
        assert res.text == "no output before it stopped"
    finally:
        runtime.install(None)
