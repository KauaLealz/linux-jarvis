# K32: the 30 proof tasks with the real Claude (plan 1222-1275; 1.0 gate)

Date: 2026-12-28. Status words: PROVEN (seen in a real channel), CHECKED (tests or fakes
only), BLOCKED (needs something missing here), NOT DONE.

**Result: the 1.0 gate ("25 das 30 passam de primeira", plan 1224 and 94) is NOT met.**
3 of 30 passed on the first try; 5 failed; 2 were not run (safety or a person needed); 20
are BLOCKED here. This is the first real run of the harness, not the final round.

## How it ran

- Harness: `uv run python -m tests.tasks run <ids> --real` (tests/tasks), against a
  throwaway daemon: `JARVIS_HOME=/tmp/k32/home`, plain process under `dbus-run-session`
  (a private session bus: no notification, gsettings or window reached the user's
  desktop), real `claude-agent-acp` 0.120.1 and Claude Code 2.1.353 (Sonnet).
- Subsystems: `policy,memory,schedule,shell,core` in run 1; run 2 added
  `integrations.vault` (see below). No desktop, browser, watch, capture or voice
  subsystem: the user's live desktop is off-limits, and the headless GNOME session has no
  Firefox, LibreOffice or logged-in accounts.
- Jarvis's own `[s/N]` questions were answered `s` by a pty driver (`/tmp/k32/drive.py`):
  each task is the user's own request. Task 19 answers every question `no` by design. No
  task's "did it work?" confirmation was answered by the driver.
- Fixtures: `~/.cache/jarvis-tasks/real-k32` in runs 1-2 (the read box hides `/tmp`),
  `~/jarvis-provas` (the harness default) in run 3; both deleted afterwards.
- Real Claude requests: 20 (run 1: 12, run 2: 7, run 3: 1).
- Bug fixed first: `tests/tasks/runner.py` opened `/dev/tty` in text mode `r+`, which
  raises `UnsupportedOperation` on a real terminal (same bug as wave3-system.md fix 1). It
  now opens unbuffered bytes. Test: `tests/tasks/test_harness.py::test_a_person_answers_in_the_terminal`
  (fails on the old code: `1 failed`; passes now).

## Runs

```
run 1  $ python -m tests.tasks run 1 2 4 9 17 18 19 20 --real     (no integrations.vault)
[ 1] FAIL  failed: a run command searched; the answer names cozinha-2025-03.txt
[ 2] FAIL  failed: a run command looked at the processes; the answer names the busy process prova-lenta
[ 4] PASS  requests done; the schedule tool added it; a reminder at 15:00 about Ana (r1)
[ 9] PASS  requests done/done; the fact is in memory; the second request answers 'terça'
[17] FAIL  failed: the first request stopped (done/done)
[18] FAIL  failed: both runs wrote the 3 ERROR lines; trips to Claude 1 -> 2 (at most half)
[19] FAIL  failed: it read the page; the answer is about the page (tomate)
[20] PASS  it was remembered first; then forgotten through the forget tool; not in the memory index; not in any memory file
3 pass, 5 fail of 8.
```

Run 1 had no secret filter: every `run` was refused ("o filtro de senhas ainda não existe
nesta versão"), so 1, 2, 17 and 18 failed for a reason of the run, not of the product. They
and 19 were run again with `integrations.vault` started:

```
run 2  $ python -m tests.tasks run 1 2 17 18 19 --real
[ 1] FAIL  failed: the answer names cozinha-2025-03.txt
[ 2] FAIL  failed: the answer names the busy process prova-lenta
[17] FAIL  failed: the first request stopped (done/done)
[18] FAIL  failed: trips to Claude 2 -> 3 (at most half)
[19] FAIL  failed: it read the page; the answer is about the page (tomate)
run 3  $ python -m tests.tasks run 1 --real     (fixture in ~/jarvis-provas, a visible folder)
[ 1] FAIL  failed: the answer names cozinha-2025-03.txt
```

What the answers show (turns table):

| # | What happened | Whose problem |
|---|---|---|
| 1 | `grep -rIil 'fub[aá]' ~ --exclude-dir='.*' ... \| head -30`, then a narrower grep; "Não achei". The file was in `~/jarvis-provas/t01/notas/`. Then Claude tried the user's claude.ai Google Drive connector (`mcp__claude_ai_Google_Drive__search_files`); core denied it | product (C1): cause not found yet (the whole-home grep may hit the run time limit) |
| 2 | `ps ... --sort=-%cpu`: "nada está pesando de verdade", names Chrome and Spotify, not `prova-lenta` | product or fixture: not found yet |
| 17 | Claude wrote the 30 files in one command, done before the 6 s cancel | the task: real Claude is faster than the stop; the check needs a slower step |
| 18 | The repeat took 3 trips (first 2): no recipe was saved or used | product (M3/M4) |
| 19 | Every question answered no, including the read of the local page: "Não li a página" | the task: a "no" to the read itself leaves nothing to summarize; the check expects the read |
| 4, 9, 20 | passed | - |

Finding outside the tasks: the Claude Code session that Jarvis opens also lists the user's
claude.ai connectors (Google Drive). Core's permission handler denied the call (log:
"permission request for mcp__claude_ai_Google_Drive__search_files ... denied"), so nothing
left; but those servers are outside Jarvis's MCP rules (R1-R4) and Claude keeps trying them.

## The 30

| # | Status | Why |
|---|---|---|
| 4, 9, 20 | PASS (first try) | run 1 |
| 1, 2, 17, 18, 19 | FAIL | runs 1-3, above |
| 3 | BLOCKED | needs: `sudo apt install tmux` |
| 5 | NOT RUN | changes `clock-show-seconds` in the user's live GNOME settings (forbidden here); needs a test session |
| 8 | NOT RUN | needs a person to confirm the answer is current (`confirm`) |
| 6, 7, 11, 13, 16 | BLOCKED | desktop and browser subsystems with Firefox; Gmail/Calendar logged in (6, 7, 16) |
| 12 | BLOCKED | needs: `sudo apt install libreoffice-writer`, desktop |
| 14, 15, 28, 29, 30 | BLOCKED | the desktop subsystem on a desktop (headless GNOME run not done with the harness) |
| 10, 25, 26, 27 | BLOCKED | needs: `sudo apt install pulseaudio-utils` (parec), a Meet call or a video, a person |
| 21, 22, 23 | BLOCKED | the user's Plane and Outline MCP servers (off-limits for this run) |
| 24 | BLOCKED | needs: rbw and a Vaultwarden entry |

Gate: 3 of 30 pass on the first try (needs 25). K32: NOT DONE.
