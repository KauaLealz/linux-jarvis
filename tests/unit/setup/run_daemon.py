"""``python -m tests.unit.setup.run_daemon``: the real daemon with the real policy and setup
subsystems, a fixed GNOME part of the analysis (no live session needed), and policy's
notification replaced by a journal: the confirmation is recorded in
``$state/confirms.jsonl`` and never clicked, so a loosening stays waiting, like a user
who has not clicked yet. Nothing shows on the desktop."""

from __future__ import annotations

import asyncio
import json
import sys

from linux_jarvis import daemon, paths
from linux_jarvis.policy import ask
from linux_jarvis.setup import analysis
from tests.unit.setup.test_analysis import fake_gio


class JournalConfirmer(ask.Confirmer):
    async def show(self, title: str, body: str, *, allow: str, deny: str, timeout: float) -> asyncio.Future[bool]:
        state = paths.resolve().state_dir
        with (state / "confirms.jsonl").open("a") as fh:
            fh.write(json.dumps({"title": title, "body": body}) + "\n")
        return asyncio.get_running_loop().create_future()  # not clicked (yet)


ask.DesktopConfirmer = JournalConfirmer  # type: ignore[misc]
analysis.collect_gio = fake_gio
daemon.SUBSYSTEMS = (("policy", "linux_jarvis.policy.service"), ("setup", "linux_jarvis.setup.service"))

if __name__ == "__main__":
    sys.exit(daemon.main())
