"""Task 3's Claude Code in ``--fake``: what the real one does that Jarvis can see, no quota.

fixtures.ClaudeBox puts it first in the box's PATH as ``claude``, so the line Jarvis types,
``claude --settings <hooks.json> [flags] "<brief>"``, starts it in the tmux terminal. It

1. writes each file of ``$JARVIS_TASKS_FAKE_CC`` (``{"files": {path: text}, "message": ...}``)
   whose name the brief mentions: Jarvis must have passed the task on;
2. keeps a session file in ``$CLAUDE_CONFIG_DIR/projects``, as the real one does;
3. runs the ``Stop`` hooks of ``--settings`` with the payload Claude Code sends, logging each
   exit code to ``$CLAUDE_CONFIG_DIR/fake-hooks.jsonl``;
4. waits at its prompt, like the real one, until the terminal closes.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path


def main(argv: list[str]) -> int:
    settings = json.loads(Path(argv[argv.index("--settings") + 1]).read_text(encoding="utf-8"))
    script = json.loads(Path(os.environ["JARVIS_TASKS_FAKE_CC"]).read_text(encoding="utf-8"))
    brief = argv[-1]
    config = Path(os.environ["CLAUDE_CONFIG_DIR"])
    session = config / "projects" / "fake" / "session.jsonl"
    session.parent.mkdir(parents=True, exist_ok=True)
    session.write_text(json.dumps({"type": "user", "cwd": os.getcwd(), "brief": brief}) + "\n", encoding="utf-8")
    for path, text in script["files"].items():
        if Path(path).name in brief:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            Path(path).write_text(text, encoding="utf-8")
    print(script["message"], flush=True)
    payload = {
        "hook_event_name": "Stop",
        "session_id": "fake",
        "cwd": os.getcwd(),
        "stop_hook_active": False,
        "last_assistant_message": script["message"],
    }
    with (config / "fake-hooks.jsonl").open("a", encoding="utf-8") as log:
        for group in settings.get("hooks", {}).get("Stop", []):
            for hook in group.get("hooks", []):
                done = subprocess.run(hook["command"], shell=True, input=json.dumps(payload), text=True, timeout=60)
                log.write(json.dumps({"event": "Stop", "exit": done.returncode}) + "\n")
    while True:  # the real one waits for the next prompt
        time.sleep(3600)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
