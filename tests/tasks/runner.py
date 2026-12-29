"""Run proof tasks against a daemon through its socket and write the results.

``--real`` talks to the daemon you already run (``uv run jarvis``), with the real Claude.
``--fake`` starts a throwaway daemon in a temporary JARVIS_HOME whose "Claude" is
fake_agent.py replaying each task's script: real policy, memory, schedule, shell and core,
no quota, no desktop, no D-Bus session. Each request is sent the way ``jarvis "<text>"`` sends
it; trips and states come from the ``turns`` table.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from linux_jarvis import errors, paths, protocol
from tests.tasks import fixtures, pre
from tests.tasks.model import Blocked, Run, Step, Task

if TYPE_CHECKING:
    from tests.tasks.notify import NotificationServer

Mode = Literal["real", "fake"]
FAKE_AGENT = Path(__file__).with_name("fake_agent.py")
#: The systemd-run stand-in (lab/bin): first in the fake daemon's PATH, so a terminal never
#: reaches your systemd user manager or opens a window on your desktop.
LAB_BIN = Path(__file__).with_name("lab") / "bin"
#: The fake daemon's ``claude`` (task 3's Claude Code in tmux): --fake never runs the real one.
FAKE_CLAUDE_CODE = Path(__file__).with_name("fake_claude_code.py")
FAKE_SUBSYSTEMS = "policy,memory,schedule,shell,core"
REAL_ROOT = Path.home() / "jarvis-provas"
FAKE_ROOT = Path.home() / ".cache" / "jarvis-tasks"  # the read box hides /tmp
#: In every run folder the harness makes, with its process id: only folders holding it are
#: ever cleaned (clean_old_runs).
MARKER = ".jarvis-tasks-run"
TURN_TIMEOUT = {"real": 900.0, "fake": 60.0}
POLL = 0.25
FIRST_TRY = 25  # plan 93: version 1.0 ships when 25 of the 30 pass on the first try


# --------------------------------------------------------------------------- daemons


class Daemon:
    """A daemon reached through its socket."""

    def __init__(self, p: paths.Paths) -> None:
        self.paths = p
        #: What the daemon's environment adds to the harness's own (Run.env).
        self.env: dict[str, str] = {}

    def call(self, cmd: str, timeout: float = 10.0, **args: Any) -> Any:
        return protocol.call(cmd, path=self.paths.socket, timeout=timeout, **args)

    def status(self) -> dict[str, Any] | None:
        try:
            data = self.call("status", timeout=3.0)
        except errors.JarvisError:
            return None
        return data if isinstance(data, dict) else None

    def client(self) -> protocol.Client:
        return protocol.Client(self.paths.socket, timeout=POLL)

    def use_script(self, script: dict[str, list[list[dict[str, Any]]]]) -> None:
        """Real Claude needs no script."""

    def close(self) -> None:
        pass


class FakeDaemon(Daemon):
    """A throwaway jarvisd whose Claude is fake_agent.py."""

    def __init__(self) -> None:
        self.home = Path(tempfile.mkdtemp(prefix="jarvis-tasks-"))
        super().__init__(paths.resolve({"JARVIS_HOME": str(self.home)}).ensure())
        self.script = self.home / "script.json"
        self.script.write_text("{}")
        self.agent_log = self.home / "agent.jsonl"
        tmux = self.home / "tmux"  # its own tmux servers, never your Jarvis's in /tmp
        tmux.mkdir(mode=0o700)
        fake_bin = self.home / "bin"
        fake_bin.mkdir()
        claude = fake_bin / "claude"
        claude.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{FAKE_CLAUDE_CODE}" "$@"\n', encoding="utf-8")
        claude.chmod(0o755)
        search = os.pathsep.join((str(LAB_BIN), str(fake_bin), os.environ.get("PATH", "")))
        self.env = {"TMUX_TMPDIR": str(tmux), "PATH": search}
        env = {k: v for k, v in os.environ.items() if k not in ("DISPLAY", "WAYLAND_DISPLAY", "JARVIS_SUBSYSTEMS")}
        env |= self.env | {
            "JARVIS_HOME": str(self.home),
            "JARVIS_SUBSYSTEMS": FAKE_SUBSYSTEMS,
            "JARVIS_ACP_ADAPTER": f"{sys.executable} {FAKE_AGENT} {self.agent_log} {self.script}",
            "DBUS_SESSION_BUS_ADDRESS": "unix:path=/nonexistent/jarvis-tasks-bus",  # stays off your desktop
        }
        self.log = (self.home / "daemon.out").open("ab")
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "linux_jarvis.daemon"],
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=self.log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        try:
            self._wait_started()
        except Exception:
            self.close()
            raise

    def _wait_started(self, seconds: float = 30.0) -> None:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError(f"the fake daemon exited ({self.proc.returncode}); see {self.home}/daemon.out")
            st = self.status()
            subs = (st or {}).get("subsystems") or {}
            if subs and all(s.get("state") not in ("starting", None) for s in subs.values()):
                return
            time.sleep(0.1)
        raise RuntimeError(f"the fake daemon did not start in {seconds:g} s; see {self.home}/daemon.out")

    def use_script(self, script: dict[str, list[list[dict[str, Any]]]]) -> None:
        self.script.write_text(json.dumps(script, ensure_ascii=False), encoding="utf-8")

    def close(self) -> None:
        with contextlib.suppress(errors.JarvisError):
            self.call("quit")
        try:
            self.proc.wait(10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(5)
        self.log.close()
        shutil.rmtree(self.home, ignore_errors=True)


# --------------------------------------------------------------------------- one task


def tty_line(prompt: str) -> str:
    """Read a line from the person at the terminal (even when stdout is redirected)."""
    # Unbuffered bytes, as in cli._read_tty_line: a text "r+" open of /dev/tty raises
    # UnsupportedOperation (not seekable) on a real terminal.
    with open("/dev/tty", "r+b", buffering=0) as tty:
        tty.write(prompt.encode())
        return tty.readline().decode(errors="replace").strip()


def next_at(hour: int) -> str:
    now = dt.datetime.now()
    at = now.replace(hour=hour, minute=0, second=0, microsecond=0)
    if at <= now:
        at += dt.timedelta(days=1)
    return at.strftime("%Y-%m-%dT%H:%M")


class TaskRunner:
    def __init__(
        self,
        daemon: Daemon,
        mode: Mode,
        *,
        ready: Iterable[str] = (),
        root: Path | None = None,
        keep: bool = False,
        human: Callable[[str], str] = tty_line,
        say: Callable[[str], None] = print,
        notifier: NotificationServer | None = None,
    ) -> None:
        self.daemon = daemon
        self.mode: Mode = mode
        self.ready = set(ready)
        self.root = root or (REAL_ROOT if mode == "real" else FAKE_ROOT / f"run-{os.getpid()}")
        self.keep = keep
        self.human = human
        self.say = say
        self.notifier = notifier  # the lab's notification stand-in: it clicks as the person

    def machine(self) -> pre.Machine:
        return pre.Machine(self.daemon.status(), self.daemon.paths.mcp_file, self.ready)

    def why_blocked(self, task: Task) -> str | None:
        if self.mode == "fake" and not task.fake_ready:
            return "no fake replay: it needs a person or the real desktop, mic or accounts (run it with --real)"
        reasons = pre.blocked(task.needs, self.machine())
        return "; ".join(reasons) or None

    def run(self, task: Task) -> dict[str, Any]:
        result: dict[str, Any] = {
            "id": task.id,
            "title": task.title,
            "group": task.group,
            "version": task.version,
            "codes": list(task.codes),
            "mode": self.mode,
            "manual_s": task.manual_s,
            "at": dt.datetime.now().isoformat(timespec="seconds"),
        }
        blocked = self.why_blocked(task)
        if blocked:
            return result | {"status": "BLOCKED", "detail": blocked}
        fx = self.root / f"t{task.id:02d}"
        shutil.rmtree(fx, ignore_errors=True)
        fx.mkdir(parents=True)
        (self.root / MARKER).write_text(str(os.getpid()))
        run = Run(task, self.mode, fx, self.daemon.paths, self.daemon.call, env=dict(self.daemon.env))
        run.vars = {
            "fx": str(fx),
            "home": str(Path.home()),
            "at15": next_at(15),
            "stamp": dt.datetime.now().strftime("%Y-%m-%d %H:%M"),
        }
        wall = time.monotonic()
        status, detail = "ERROR", ""
        if self.notifier is not None:
            self.notifier.begin(task.notify)
            run.notices = []
            run.notes["notices"] = self.notifier.log  # what was shown so far, for a step to wait on
        try:
            run.started = time.time()
            if task.setup is not None:
                task.setup(run)
            self.daemon.use_script(self._script(task, run))
            for step in task.steps:
                self._step(step, run)
            if self.notifier is not None:
                run.notices = self.notifier.log()
            verdict = task.check(run)
            status, detail = ("PASS" if verdict.ok else "FAIL"), verdict.detail
            if verdict.ok and task.confirm:
                status, detail = self._confirm(task, status, detail)
        except Blocked as exc:  # a precondition only the setup can see
            status, detail = "BLOCKED", str(exc)
        except Exception as exc:  # a broken setup or step is the harness's failure, not the task's
            detail = f"{type(exc).__name__}: {exc}"
            result["traceback"] = traceback.format_exc(limit=5)
        finally:
            with contextlib.suppress(Exception):
                if task.teardown is not None:
                    task.teardown(run)
            fixtures.stop_all(run)
            if self.notifier is not None:
                self.notifier.begin(())  # nobody answers between tasks
        result |= {
            "status": status,
            "detail": detail,
            "seconds": round(run.seconds, 2),
            "wall_s": round(time.monotonic() - wall, 2),
            "trips": run.trips,
            "turns": run.turns,
            "asks": [{k: a.get(k) for k in ("title", "fields", "answer")} for a in run.asks],
        }
        if run.notices is not None:
            result["notifications"] = [{k: n[k] for k in ("title", "pressed")} for n in run.notices]
        if task.manual_s:
            result["vs_manual"] = round(run.seconds / task.manual_s, 2)
        if status in ("PASS", "BLOCKED") and not self.keep:
            shutil.rmtree(fx, ignore_errors=True)
        else:
            result["fixtures"] = str(fx)
        return result

    def _confirm(self, task: Task, status: str, detail: str) -> tuple[str, str]:
        if self.mode == "fake":
            return status, detail + "; not confirmed by a person (fake)"
        reply = self.human(f"\n[{task.id}] {task.confirm} [s/n] ")
        if reply.lower() in ("s", "sim", "y", "yes"):
            return status, detail + "; you confirmed"
        return "FAIL", detail + "; you said the result is wrong"

    def _script(self, task: Task, run: Run) -> dict[str, list[list[dict[str, Any]]]]:
        script: dict[str, list[list[dict[str, Any]]]] = {}
        for step in task.steps:
            if step.kind == "ask" and step.fake is not None:
                script.setdefault(run.fill(step.text), []).append(run.fill_obj(list(step.fake)))
        return script

    # ----------------------------------------------------------------- steps

    def _step(self, step: Step, run: Run) -> None:
        if step.kind == "ask":
            first = len(run.events)
            done = self._exchange(protocol.request("ask", text=run.fill(step.text), tty=False), step, run)
            data = done.get("data") or {}
            if data.get("turn_id") is not None:
                run.turns.append(int(data["turn_id"]))
                run.shown[int(data["turn_id"])] = "\n".join(str(e["show"]) for e in run.events[first:] if e.get("show"))
            elif done.get("state") == protocol.STATE_CANCELLED:
                self._find_cancelled_turn(run)
        elif step.kind == "cmd":
            # tty: the harness answers questions here, like `jarvis undo` in a terminal (else undo's
            # restore question has no channel and is refused at once).
            done = self._exchange(protocol.request(step.text, tty=True, **run.fill_obj(step.args)), step, run)
            run.notes[step.name or step.text] = done.get("data")
        elif step.kind == "wait":
            time.sleep(step.seconds)
        elif step.kind == "human":
            if self.mode == "fake":
                raise RuntimeError("a person is needed for this step")
            self.human(f"\n[{run.task.id}] {run.fill(step.text)}\n  Enter: ")
            run.notes["human_at"] = time.time()
        elif step.kind == "probe":
            assert step.probe is not None
            run.notes[step.name] = step.probe(run)
        elif step.kind == "click":
            self._click(step, run)

    def _click(self, step: Step, run: Run) -> None:
        """The person answers a notification: the lab's stand-in presses the button; on a
        desktop the person clicks it and presses Enter. ``notes[name]`` is what was pressed."""
        assert step.press is not None
        key = step.name or "click"
        if self.notifier is not None:
            shown = self.notifier.press_when(step.press, step.seconds or 30.0)
            run.notes[key] = shown.pressed if shown is not None else None
            return
        if self.mode == "fake":
            raise RuntimeError("a person (or --notifications in the lab) is needed to answer a notification")
        self.human(f"\n[{run.task.id}] {run.fill(step.text)}\n  Enter: ")
        run.notes[key] = "person"

    def _find_cancelled_turn(self, run: Run) -> None:
        """A cancelled request answers no turn id: take the newest turn this run did not see."""
        rows = run.query("SELECT id FROM turns WHERE started >= ? ORDER BY id DESC LIMIT 1", run.started)
        if rows and rows[0]["id"] not in run.turns:
            run.turns.append(int(rows[0]["id"]))

    def _exchange(self, request: dict[str, Any], step: Step, run: Run) -> dict[str, Any]:
        """Send one request and read until done, answering questions and cancelling on time."""
        started = time.monotonic()
        cancelled = False
        limit = TURN_TIMEOUT[self.mode]
        try:
            with self.daemon.client() as client:
                client.send(request)
                while True:
                    elapsed = time.monotonic() - started
                    if not cancelled and (
                        (step.cancel_after is not None and elapsed >= step.cancel_after)
                        or (step.cancel_when is not None and step.cancel_when(run))
                        or elapsed >= limit
                    ):
                        client.send(protocol.CANCEL)
                        cancelled = True
                    try:
                        msg = client.read()
                    except errors.JarvisError as exc:
                        if exc.code == "daemon_busy":
                            if elapsed > limit + 30:
                                raise TimeoutError(f"no done after {elapsed:.0f} s") from exc
                            continue
                        raise
                    if msg is None:
                        raise ConnectionError("the daemon closed the connection before done")
                    run.events.append(msg)
                    if msg.get("ev") == protocol.EV_ASK:
                        value = self._answer(msg, step)
                        run.asks.append(msg | {"answer": value})
                        client.send(protocol.answer(int(msg.get("id", 0)), value))
                    elif msg.get("ev") == protocol.EV_DONE:
                        return msg
        finally:
            if step.kind == "ask":
                run.seconds += time.monotonic() - started

    def _answer(self, msg: dict[str, Any], step: Step) -> str:
        value = step.answer(msg) if step.answer is not None else None
        if value is not None:
            return value
        if self.mode == "fake":
            return "yes"
        from linux_jarvis.cli import _answer_ask  # the same question screen as jarvis "<text>"

        return _answer_ask(msg, False)


# --------------------------------------------------------------------------- results


def run_tasks(tasks: Iterable[Task], runner: TaskRunner) -> list[dict[str, Any]]:
    results = []
    for task in tasks:
        runner.say(f"[{task.id:2d}] {task.title} ...")
        res = runner.run(task)
        runner.say(f"     {res['status']}  {res['detail']}")
        results.append(res)
    if runner.root.exists() and all(p.name == MARKER for p in runner.root.iterdir()):
        shutil.rmtree(runner.root)
    return results


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def clean_old_runs(base: Path = FAKE_ROOT) -> list[Path]:
    """Remove the run folders earlier runs left under ``base`` (fixtures of failed tasks).
    They sit in the home, where a home-wide search finds them (acceptance-3: task 1 found a
    copy of its own file there). Only folders with the harness's marker go, and never one
    whose run is still going (a run in parallel)."""
    gone = []
    for folder in sorted(base.glob("run-*")):
        try:
            pid = int((folder / MARKER).read_text())
        except (OSError, ValueError):
            continue  # not made by the harness, or by one before the marker: left alone
        if pid != os.getpid() and _alive(pid):
            continue
        shutil.rmtree(folder, ignore_errors=True)
        gone.append(folder)
    return gone


def summary(results: list[dict[str, Any]]) -> str:
    count = {s: sum(1 for r in results if r["status"] == s) for s in ("PASS", "FAIL", "BLOCKED", "ERROR")}
    parts = ", ".join(f"{n} {s.lower()}" for s, n in count.items() if n)
    return f"{parts} of {len(results)}. Version 1.0 needs {FIRST_TRY} of 30 passing on the first try (plan 93)."


def markdown(results: list[dict[str, Any]], mode: Mode) -> str:
    lines = [
        f"# Proof tasks, {mode} run, {dt.datetime.now():%Y-%m-%d %H:%M}",
        "",
        summary(results),
        "",
        "| # | Task | Version | Result | Time (s) | Trips | By hand (s) | Detail |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for r in results:
        hand = f"{r['manual_s']:g}" if r.get("manual_s") else "-"
        took = f"{r['seconds']:.1f}" if "seconds" in r else "-"
        detail = str(r.get("detail", "")).replace("|", "\\|")
        lines.append(
            f"| {r['id']} | {r['title']} | {r['version']} | {r['status']} | {took} | {r.get('trips', '-')} "
            f"| {hand} | {detail} |"
        )
    return "\n".join(lines) + "\n"


def write_results(results: list[dict[str, Any]], mode: Mode, out: Path) -> tuple[Path, Path]:
    out.mkdir(parents=True, exist_ok=True)
    stem = f"{mode}-{dt.datetime.now():%Y%m%d-%H%M%S}"
    js, md = out / f"{stem}.json", out / f"{stem}.md"
    js.write_text(json.dumps({"mode": mode, "results": results}, ensure_ascii=False, indent=2) + "\n")
    md.write_text(markdown(results, mode))
    return js, md
