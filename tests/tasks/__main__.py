"""uv run python -m tests.tasks run [ids] [--real|--fake] | list | matrix  (see docs/tasks.md)."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from linux_jarvis import paths
from tests.tasks import pre
from tests.tasks.catalog import BY_ID, TASKS
from tests.tasks.model import Task
from tests.tasks.runner import Daemon, FakeDaemon, TaskRunner, clean_old_runs, run_tasks, summary, write_results

OUT = Path(__file__).with_name("results")


def pick(ids: list[str]) -> list[Task]:
    """ "1 3 5-9" -> those tasks; nothing -> all 30."""
    if not ids:
        return list(TASKS)
    chosen: list[int] = []
    for word in ",".join(ids).replace(" ", ",").split(","):
        if not word:
            continue
        low, _, high = word.partition("-")
        chosen += range(int(low), int(high or low) + 1)
    unknown = [n for n in chosen if n not in BY_ID]
    if unknown:
        raise SystemExit(f"no task {unknown[0]}: the ids go from 1 to 30")
    return [BY_ID[n] for n in dict.fromkeys(chosen)]


def ready_set(value: str) -> set[str]:
    names = {n.strip() for n in value.split(",") if n.strip()}
    bad = names - set(pre.READY)
    if bad:
        raise SystemExit(f"--ready knows {', '.join(pre.READY)}; not {', '.join(sorted(bad))}")
    return names


def cmd_run(args: argparse.Namespace) -> int:
    mode = "real" if args.real else "fake"
    notifier = None
    if args.notifications:  # the lab only: it refuses to start where a desktop owns the name
        from tests.tasks.notify import NotificationServer

        if unready := pre.lab_unready():
            raise SystemExit(unready)
        try:
            notifier = NotificationServer().start()
        except RuntimeError as exc:
            raise SystemExit(str(exc)) from None
    for gone in clean_old_runs():
        print(f"removed an old run folder: {gone}")
    daemon: Daemon = Daemon(paths.resolve()) if mode == "real" else FakeDaemon()
    try:
        runner = TaskRunner(daemon, mode, ready=ready_set(args.ready), keep=args.keep, notifier=notifier)
        results = run_tasks(pick(args.ids), runner)
    finally:
        daemon.close()
        if notifier is not None:
            notifier.close()
    js, md = write_results(results, mode, Path(args.out))
    print(f"\n{summary(results)}\nResults: {md}\n         {js}")
    return 0 if all(r["status"] in ("PASS", "BLOCKED") for r in results) else 1


def cmd_list(_args: argparse.Namespace) -> int:
    for t in TASKS:
        fake = "fake" if t.fake_ready else "    "
        print(f"{t.id:2d}  {t.version}  {fake}  {t.title}  [{', '.join(t.codes)}]  needs: {', '.join(t.needs)}")
    return 0


def cmd_matrix(args: argparse.Namespace) -> int:
    """Which tasks can run here now, from the running daemon (if any) and the PC."""
    from linux_jarvis.core.adapter import adapter_command

    daemon = Daemon(paths.resolve())
    machine = pre.Machine(daemon.status(), daemon.paths.mcp_file, ready_set(args.ready))
    down = machine.status is None
    adapter = adapter_command(daemon.paths)
    print("daemon: " + ("not running: start it with uv run jarvis" if down else "running"))
    missing = "missing (claude-agent-acp, see packaging/install.sh)"
    print("Claude connector: " + (" ".join(adapter) if adapter else missing))
    can = 0
    for t in TASKS:
        reasons = [r for r in pre.blocked(t.needs, machine) if not (down and "daemon is not running" in r)]
        can += not reasons
        state = "BLOCKED" if reasons else ("ready once the daemon runs" if down else "ready")
        print(f"{t.id:2d}  {state:26}  {t.title}")
        for r in reasons:
            print(f"      - {r}")
    print(f"\n{can} of {len(TASKS)} can run with --real" + (" once the daemon runs" if down else "") + ".")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tests.tasks", description="The 30 proof tasks (plan 1222-1275).")
    sub = parser.add_subparsers(dest="cmd", required=True)
    run = sub.add_parser("run", help="run tasks and write results")
    run.add_argument("ids", nargs="*", help="task ids: 1 3 5-9 (default: all)")
    how = run.add_mutually_exclusive_group()
    how.add_argument("--real", action="store_true", help="your running daemon and the real Claude (uses quota)")
    how.add_argument("--fake", action="store_true", help="a throwaway daemon with a scripted Claude (default)")
    run.add_argument("--ready", default="", help=f"what you confirm is ready: {', '.join(pre.READY)}")
    run.add_argument("--out", default=str(OUT), help="folder for the results (default: tests/tasks/results)")
    run.add_argument("--keep", action="store_true", help="keep the fixture folders of passing tasks too")
    run.add_argument(
        "--notifications",
        action="store_true",
        help="isolated lab only: serve the notifications and click them as the task's person (docs/tasks.md)",
    )
    run.set_defaults(fn=cmd_run)
    sub.add_parser("list", help="the tasks, their codes and preconditions").set_defaults(fn=cmd_list)
    matrix = sub.add_parser("matrix", help="which tasks can run on this PC now")
    matrix.add_argument("--ready", default="", help="what you confirm is ready")
    matrix.set_defaults(fn=cmd_matrix)
    args = parser.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
