"""The K01 kit's command line: the order of the steps, the dry run, the results files.

    uv run python -m scripts.measure                 # the real run, on your PC (docs/measure.md)
    uv run python -m scripts.measure --dry-run       # what each step will do and what is missing
    uv run python -m scripts.measure --simulate      # fixture audio, fake Claude, fake desktop
    uv run python -m scripts.measure --only tts,claude --models haiku --count 2

Results: ``<state>/measure-<date>.json`` and ``.md`` (``~/.local/state/jarvis``). A second
run on the same day updates the rows it measured and keeps the others, so steps can run
on their own (``--only weight`` later in the day). ``--simulate`` writes
``measure-<date>-simulate.*`` and never mixes with the real numbers.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import shutil
import sys
import tempfile
from dataclasses import asdict, fields
from datetime import date
from pathlib import Path
from typing import Any

from scripts.measure import budget, sources
from scripts.measure.budget import Row
from scripts.measure.prompt import Prompter, Quit
from scripts.measure.steps import STEPS, Blocked, Counts, Kit, Step, explain

from linux_jarvis import paths
from linux_jarvis.audio import models
from linux_jarvis.config import Config

#: ``--simulate`` runs in seconds: fewer items unless the command line asks for more.
SIMULATE_COUNTS = Counts(
    calls=4, talk_minutes=0.5, requests=4, commands=4, claude=3, tts=3, reads=2, weight_minutes=0.05
)

INTRO = """\
Jarvis measurement kit (K01, version 0.0)

It measures on this PC what decides the 0.1 build: your voice and microphone, your
speakers' echo, Claude's speed with your login, Edge TTS on your internet, Gmail,
Calendar and Meet in your browser, the apps you use and the weight with everything on.
Each step says what it does and waits: Enter starts it, Esc skips it, q stops the kit
(what was measured is still saved). Reading windows is read-only: nothing is clicked,
typed or sent, and no window text, audio or free talk is saved, only numbers.
Results: {out}
"""


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(prog="python -m scripts.measure", description="Jarvis K01 measurement kit")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="explain every step and check what is missing")
    mode.add_argument("--simulate", action="store_true", help="fixture audio, the fake ACP adapter, a fake desktop")
    ap.add_argument("--yes", action="store_true", help="do not wait for Enter (each step starts at once)")
    ap.add_argument("--only", default="", help="comma list of steps: " + ",".join(s.name for s in STEPS))
    ap.add_argument("--skip", default="", help="comma list of steps to leave out")
    ap.add_argument("--count", type=int, help="items per step (calls, requests, commands, Claude, TTS)")
    ap.add_argument("--models", default="sonnet,haiku", help="Claude models to time (default: sonnet,haiku)")
    for f in fields(Counts):
        kind = float if f.type in ("float", float) else int
        ap.add_argument(f"--{f.name.replace('_', '-')}", type=kind, dest=f.name, help=f"default {f.default}")
    return ap.parse_args(argv)


def counts_from(args: argparse.Namespace) -> Counts:
    base = SIMULATE_COUNTS if args.simulate else Counts()
    values = asdict(base)
    if args.count is not None:
        for name in ("calls", "requests", "commands", "claude", "tts"):
            values[name] = args.count
    for name in values:
        if getattr(args, name, None) is not None:
            values[name] = getattr(args, name)
    return Counts(**values)


def chosen_steps(args: argparse.Namespace) -> list[Step]:
    names = {s.name for s in STEPS}
    only = {n for n in args.only.split(",") if n}
    skip = {n for n in args.skip.split(",") if n}
    unknown = (only | skip) - names
    if unknown:
        raise SystemExit(f"unknown step: {', '.join(sorted(unknown))} (steps: {', '.join(s.name for s in STEPS)})")
    return [s for s in STEPS if (not only or s.name in only) and s.name not in skip]


def results_path(state_dir: Path, mode: str, day: str) -> Path:
    suffix = "-simulate" if mode == "simulate" else ""
    return state_dir / f"measure-{day}{suffix}.json"


def load_rows(path: Path) -> dict[str, Row]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    rows = {}
    for key, r in (data.get("rows") or {}).items():
        rows[key] = Row(key, r.get("value"), r.get("status", "not measured"), r.get("detail", ""), r.get("samples", []))
    return rows


def save(kit: Kit, path: Path, day: str) -> Path:
    rows = {**load_rows(path), **kit.rows}
    total = budget.total_row(rows)
    data: dict[str, Any] = {
        "version": 1,
        "date": day,
        "mode": kit.mode,
        "counts": asdict(kit.counts),
        "models": list(kit.models),
        "machine": {
            "kernel": os.uname().release,
            "desktop": os.environ.get("XDG_CURRENT_DESKTOP", ""),
            "session": os.environ.get("XDG_SESSION_TYPE", ""),
        },
        "rows": {k: r.to_dict() for k, r in rows.items()},
        "total": total.to_dict(),
        "notes": kit.notes,
    }
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    md = path.with_suffix(".md")
    md.write_text(budget.markdown(rows, mode=kit.mode, date=day, notes=kit.notes), encoding="utf-8")
    kit.rows = rows
    return md


# --------------------------------------------------------------------------- dry run


def missing_for(step: Step, kit: Kit) -> list[str]:
    """What the step needs that this PC does not have now (checked without side effects)."""
    out: list[str] = []
    if step.name in ("wake", "stt", "echo"):
        installed = not models.missing_required(models.verify(kit.user.models_dir))
        if not installed and not (sources.RESEARCH_CACHE / f"sherpa-onnx-nemo-{models.PARAKEET_DIR}").exists():
            out.append(f"voice models (installer; or JARVIS_RESEARCH_CACHE, now {sources.RESEARCH_CACHE})")
        if need := sources.RealAudio.capture_ready():
            out.append(f"parec or pw-record ({need})")
    if step.name == "claude":
        from linux_jarvis.core import adapter

        if not adapter.adapter_command(kit.user):
            out.append("claude-agent-acp (installer, or JARVIS_ACP_ADAPTER)")
        if not adapter.claude_executable():
            out.append("Claude Code (claude) logged in")
    if step.name in ("web", "apps"):
        from linux_jarvis.desktop import atspi

        if not atspi.available():
            out.append("Atspi (sudo apt install gir1.2-atspi-2.0)")
        if not (os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY")):
            out.append("a graphical session")
    if step.name == "weight" and sources.daemon_pid(kit.user) is None:
        out.append("jarvisd running (start it with `jarvis` before this step)")
    return out


def dry_run(kit: Kit, steps: list[Step]) -> int:
    p = kit.prompter
    p.info(INTRO.format(out=results_path(kit.user.state_dir, "real", date.today().isoformat())))
    p.info("Dry run: nothing is recorded, sent, read or saved.")
    for step in steps:
        p.info("")
        p.info(f"== {step.title}  [{step.name}]")
        p.info(explain(step, kit))
        p.info(f"   fills: {', '.join(step.keys)}")
        missing = missing_for(step, kit)
        p.info(f"   ready: {'yes' if not missing else 'no, needs ' + '; '.join(missing)}")
    p.info("")
    p.info("Time budget lines the kit fills (plan 1597-1621):")
    for line in budget.budget_lines({}):
        p.info("   " + line)
    return 0


# --------------------------------------------------------------------------- run


def _mark(kit: Kit, step: Step, status: str, why: str) -> None:
    for key in step.keys:
        if key not in kit.rows:
            kit.rows[key] = Row(key, None, status, why)


async def run(kit: Kit, steps: list[Step], out: Path) -> int:
    p = kit.prompter
    p.info(INTRO.format(out=out))
    if kit.mode == "simulate":
        p.info("SIMULATE: fixture audio, the fake ACP adapter and a fake desktop; no plan usage, no network.")
    try:
        for step in steps:
            if not p.step(step.title, explain(step, kit)):
                _mark(kit, step, "skipped", "skipped by you")
                continue
            try:
                await step.run(kit)
            except Blocked as exc:
                p.info(f"   BLOCKED: {exc}")
                _mark(kit, step, "blocked", str(exc))
            except Quit:
                raise
            except Exception as exc:  # one broken step never loses the others' numbers
                logging.getLogger(__name__).debug("step %s failed", step.name, exc_info=True)
                p.info(f"   BLOCKED: {type(exc).__name__}: {exc}")
                _mark(kit, step, "blocked", f"{type(exc).__name__}: {str(exc)[:160]}")
    except Quit:
        p.info("\nStopped. Saving what was measured.")
    finally:
        if kit.audio is not None:
            kit.audio.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    mode = "dry" if args.dry_run else "simulate" if args.simulate else "real"
    user = paths.resolve()
    steps = chosen_steps(args)
    day = date.today().isoformat()
    out = results_path(user.state_dir, mode, day)
    interactive = not args.yes and sys.stdin.isatty() and mode == "real"
    work_root = Path(tempfile.mkdtemp(prefix="jarvis-measure-"))
    try:
        kit = Kit(
            mode=mode,
            prompter=Prompter(interactive=interactive),
            user=user,
            work=sources.work_paths(work_root),
            config=Config.load(user.config_file),
            counts=counts_from(args),
            models=tuple(m.strip() for m in args.models.split(",") if m.strip()),
        )
        if mode == "dry":
            return dry_run(kit, steps)
        asyncio.run(run(kit, steps, out))
        md = save(kit, out, day)
        kit.prompter.info("\nTime budget (plan 1597-1621):")
        for line in budget.budget_lines(kit.rows):
            kit.prompter.info("   " + line)
        kit.prompter.info(f"\nSaved: {out}\n       {md}")
        return 0
    finally:
        shutil.rmtree(work_root, ignore_errors=True)  # holds the memory copy: never left behind
