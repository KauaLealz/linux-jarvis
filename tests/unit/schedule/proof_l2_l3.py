"""Proof harness (not a test): L2 and L3 through a real daemon, with no Claude quota.

    uv run python -m tests.unit.schedule.proof_l2_l3

The daemon runs real policy, memory, schedule, shell, core and watch; Claude is
tests/tasks/fake_agent.py replaying the tool calls below through MCP-over-ACP. Isolation
follows docs/dev/libraries-desktop-audio.md section 15: an empty private bus stands in for
the system bus, ``dbus-run-session`` gives a private session bus, and the XDG dirs are
temporary. On that session bus the fake notification server of the watch proofs records
every notification (and presses a button when asked). Requests go in the way a person sends
them: the ``jarvis`` CLI.

Voice installs the question channel of scheduled requests (a notification with buttons),
but voice needs the microphone; the "proofask" subsystem below installs that same
``NotificationAsk`` in its place. Everything lives under ~/.cache/jarvis-l2l3-proof (the
``run`` sandbox hides /tmp) and is removed at the start of the next run.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from linux_jarvis import errors, paths, protocol, tools
from linux_jarvis.policy.types import Origin, RequestContext
from linux_jarvis.server import Reply, Request
from linux_jarvis.subsystem import DaemonContext, Subsystem
from linux_jarvis.tools import runtime

ROOT = Path.home() / ".cache" / "jarvis-l2l3-proof"
FAKE_AGENT = Path(__file__).resolve().parents[2] / "tasks" / "fake_agent.py"
SUBSYSTEMS = "policy,memory,schedule,shell,core,watch,proofask"


class ProofAsk(Subsystem):
    name = "proofask"

    async def start(self, ctx: DaemonContext) -> None:
        from linux_jarvis.audio.ask import NotificationAsk

        ctx.set_ask_channel(Origin.SCHEDULE, lambda req: NotificationAsk())
        ctx.commands.add("proof_recipe", self.save_recipe)

    async def save_recipe(self, req: Request, reply: Reply) -> dict[str, Any]:
        with runtime.using_request(RequestContext(origin=Origin.CLI, turn_id=0, peer=req.peer)):
            result = await tools.call("recipe", {"action": "save", **req.args})
        return {"message": result.to_text()}


def create() -> Subsystem:
    return ProofAsk()


# --------------------------------------------------------------------------- scenario


def tool(tool_name: str, /, **args: Any) -> dict[str, Any]:
    return {"tool": tool_name, "args": args}


def say(text: str) -> dict[str, Any]:
    return {"say": text}


class Proof:
    def __init__(self, real: bool) -> None:
        self.real = real
        self.home = ROOT / "home"
        self.rig = ROOT / "rig"
        self.fx = ROOT / "fx"
        self.dl = ROOT / "Downloads"
        for d in (self.home, self.rig, self.fx, self.dl):
            d.mkdir(parents=True)
        self.script = ROOT / "script.json"
        self.scripts: dict[str, list[list[dict[str, Any]]]] = {}
        self.script.write_text("{}")
        self.paths = paths.resolve({"JARVIS_HOME": str(self.home)}).ensure()
        self.env = {k: v for k, v in os.environ.items() if k not in ("DISPLAY", "WAYLAND_DISPLAY")}
        self.env |= {
            "JARVIS_HOME": str(self.home),
            "JARVIS_SUBSYSTEMS": SUBSYSTEMS,
            "JARVIS_ACP_ADAPTER": os.environ["JARVIS_REAL_ADAPTER"]
            if real
            else f"{sys.executable} {FAKE_AGENT} {ROOT / 'agent.jsonl'} {self.script}",
            "RIG": str(self.rig),
        }
        self.procs: list[subprocess.Popen[bytes]] = []
        self.out = (ROOT / "daemon.out").open("ab")

    def spawn(self, *args: str) -> None:
        proc = subprocess.Popen(
            [sys.executable, *args], env=self.env, stdout=self.out, stderr=subprocess.STDOUT, start_new_session=True
        )
        self.procs.append(proc)

    def start(self) -> None:
        self.spawn("-m", "tests.unit.watch.fake_notify_server")
        time.sleep(1.0)
        self.spawn("-m", "tests.unit.schedule.proof_l2_l3", "daemon")
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            try:
                subs = protocol.call("status", path=self.paths.socket, timeout=3.0).get("subsystems") or {}
            except errors.JarvisError:
                subs = {}
            if subs and all(s.get("state") not in ("starting", None) for s in subs.values()):
                print("subsystems:", {k: v.get("state") for k, v in subs.items()})
                return
            time.sleep(0.2)
        raise SystemExit(f"the daemon did not start; see {ROOT / 'daemon.out'}")

    def stop(self) -> None:
        with contextlib.suppress(errors.JarvisError):
            protocol.call("quit", path=self.paths.socket, timeout=5.0)
        for proc in reversed(self.procs):
            proc.terminate()
            try:
                proc.wait(10)
            except subprocess.TimeoutExpired:
                proc.kill()
        self.out.close()

    def jarvis(self, *args: str) -> str:
        print("$ jarvis " + " ".join(json.dumps(a, ensure_ascii=False) if " " in a else a for a in args))
        done = subprocess.run(
            [sys.executable, "-m", "linux_jarvis.cli", *args],
            env=self.env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=300,
        )
        text = (done.stdout + done.stderr).strip()
        print("  " + text.replace("\n", "\n  "))
        return text

    def reminders(self) -> None:
        print("$ (socket) reminders")
        for row in protocol.call("reminders", path=self.paths.socket, timeout=5.0)["reminders"]:
            print("  " + json.dumps(row, ensure_ascii=False))

    def fake(self, request: str, *steps: dict[str, Any]) -> None:
        if self.real:
            return
        self.scripts[request] = [list(steps)]
        self.script.write_text(json.dumps(self.scripts, ensure_ascii=False), encoding="utf-8")

    def notices(self) -> list[dict[str, Any]]:
        try:
            lines = (self.rig / "notify.jsonl").read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        return [json.loads(x) for x in lines if x.strip()]

    def wait_notice(self, seen: int, *, seconds: float) -> dict[str, Any]:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            got = self.notices()
            if len(got) > seen:
                print("  notification:", json.dumps(got[seen], ensure_ascii=False))
                return got[seen]
            time.sleep(0.05)
        raise SystemExit(f"no notification in {seconds:g} s; see {ROOT}")

    def download(self, name: str) -> float:
        part = self.dl / f"{name}.part"
        part.write_bytes(b"%PDF-1.4 proof\n" * 100)
        time.sleep(1.0)
        part.rename(self.dl / name)
        return time.monotonic()

    # ----------------------------------------------------------------- L2

    def l2(self) -> None:
        print("\n== L2 a request: 'Me avisa quando o download acabar.'")
        request = "Me avisa quando o download acabar."
        self.fake(
            request,
            tool("schedule", action="add", when="after download", do="O download terminou."),
            say("Combinado, aviso quando o download terminar."),
        )
        self.jarvis(request)
        seen = len(self.notices())
        renamed = self.download("relatorio.pdf")
        self.wait_notice(seen, seconds=10)
        print(f"  notified {time.monotonic() - renamed:.2f} s after the rename")
        seen = len(self.notices())
        self.download("outro.pdf")
        time.sleep(3.0)
        print(f"  a second download, not asked for: {len(self.notices()) - seen} notifications (one-shot)")

        print("\n== L2 from the terminal")
        self.jarvis("watch", "--for", "download", "--note", "Chegou o instalador.")
        seen = len(self.notices())
        renamed = self.download("instalador.deb")
        self.wait_notice(seen, seconds=10)
        print(f"  notified {time.monotonic() - renamed:.2f} s after the rename")

    # ----------------------------------------------------------------- L3

    def l3(self) -> None:
        print("\n== L3 save a recipe, then schedule it as a daily routine")
        project = self.fx / "projeto"
        recipe = {
            "name": "preparar-ambiente",
            "steps": [{"run": {"command": f"mkdir -p {project} && echo pronto > {project}/LEIA.txt", "changes": True}}],
            "check": {"files": [f"{project}/LEIA.txt"]},
        }
        if self.real:
            print("$ (socket) proof_recipe")
            print("  " + protocol.call("proof_recipe", path=self.paths.socket, timeout=10.0, **recipe)["message"])
            routine = "Daqui a 1 minuto, e depois todo dia nesse horário, prepara meu ambiente."
        else:
            save = "Salva a receita preparar-ambiente: cria a pasta do projeto com um LEIA.txt."
            self.fake(save, tool("recipe", action="save", **recipe), say("Salvei a receita preparar-ambiente."))
            self.jarvis(save)
            routine = "Todo dia às 9h, prepara meu ambiente."
        due = (dt.datetime.now() + dt.timedelta(seconds=25)).strftime("%Y-%m-%dT%H:%M:%S")
        do = "Run the recipe preparar-ambiente to prepare the user's work environment, then say what it did."
        self.fake(
            routine,
            tool("schedule", action="add", when=due, repeat="daily", do=do),
            say("Agendei: todo dia às 9h preparo o seu ambiente."),
        )
        self.fake(
            do,
            tool("recipe", action="run", name="preparar-ambiente"),
            say("Preparei o ambiente: a pasta projeto e o LEIA.txt estão prontos."),
        )
        seen = len(self.notices())
        self.jarvis(routine)
        self.reminders()
        print("  waiting for the run")
        question = self.wait_notice(seen, seconds=150)
        yes = next(b for b in question["buttons"] if b)
        print(f"  pressing {yes!r} on the question")
        (self.rig / "press").write_text(yes)
        self.wait_notice(seen + 1, seconds=240)
        print(f"  {project / 'LEIA.txt'} exists: {(project / 'LEIA.txt').exists()}")
        self.reminders()
        self.jarvis("log")
        with contextlib.suppress(OSError):
            for line in (ROOT / "agent.jsonl").read_text(encoding="utf-8").splitlines():
                entry = json.loads(line)
                if entry.get("kind") == "task_tool":
                    print("  fake Claude called:", json.dumps(entry, ensure_ascii=False)[:300])


def isolated_env() -> dict[str, str]:
    drop = ("DISPLAY", "WAYLAND_DISPLAY", "DBUS_SESSION_BUS_ADDRESS", "AT_SPI_BUS_ADDRESS", "PULSE_SERVER")
    env = {k: v for k, v in os.environ.items() if k not in (*drop, "PIPEWIRE_REMOTE", "SESSION_MANAGER")}
    for name in ("run", "config", "data", "cache", "state"):
        (ROOT / name).mkdir(mode=0o700, parents=True)
    env |= {f"XDG_{k}": str(ROOT / v) for k, v in (("RUNTIME_DIR", "run"), ("CONFIG_HOME", "config"))}
    env |= {f"XDG_{k}_HOME": str(ROOT / v) for k, v in (("DATA", "data"), ("CACHE", "cache"), ("STATE", "state"))}
    env |= {"GSETTINGS_BACKEND": "memory", "DBUS_SYSTEM_BUS_ADDRESS": f"unix:path={ROOT / 'run' / 'sysbus'}"}
    return env


def main() -> int:
    if sys.argv[1:] == ["daemon"]:
        from linux_jarvis import daemon

        daemon.SUBSYSTEMS = (*daemon.SUBSYSTEMS, ("proofask", "tests.unit.schedule.proof_l2_l3"))
        return daemon.main()
    if sys.argv[1:2] == ["scenario"]:
        proof = Proof(real=sys.argv[2:] == ["--real"])
        try:
            proof.start()
            proof.jarvis("watch", "off")  # no proactive looks during the proof
            proof.l2()
            proof.l3()
        finally:
            proof.stop()
        return 0
    shutil.rmtree(ROOT, ignore_errors=True)
    env = isolated_env()
    (ROOT / "config" / "user-dirs.dirs").write_text(f'XDG_DOWNLOAD_DIR="{ROOT / "Downloads"}"\n')
    sysbus = subprocess.Popen(
        ["dbus-daemon", "--session", f"--address={env['DBUS_SYSTEM_BUS_ADDRESS']}", "--nofork", "--nopidfile"],
        env=env,
    )
    try:
        real = ["--real"] if "--real" in sys.argv else []
        cmd = ["dbus-run-session", "--", sys.executable, "-m", "tests.unit.schedule.proof_l2_l3", "scenario", *real]
        return subprocess.run(cmd, env=env, stderr=(ROOT / "bus.log").open("ab")).returncode
    finally:
        sysbus.terminate()
        sysbus.wait(5)


if __name__ == "__main__":
    sys.exit(main())
