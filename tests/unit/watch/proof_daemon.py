"""Run the real daemon with the proof rig in front of watch.

    RIG=/tmp/x/rig JARVIS_HOME=/tmp/x JARVIS_SUBSYSTEMS=rig,watch \
        uv run python -m tests.unit.watch.proof_daemon

Only for proofs (docs/dev/evidence/wave2-watch.md).
"""

from __future__ import annotations

import sys

from linux_jarvis import daemon

if __name__ == "__main__":
    daemon.SUBSYSTEMS = (("rig", "tests.unit.watch.rig"), *daemon.SUBSYSTEMS)
    sys.exit(daemon.main())
