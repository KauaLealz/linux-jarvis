# Fix pass 2: the proof-task harness (K32, tests/tasks)

Date: 2026-12-29. Follows `acceptance-2.md` ("For the owners", tests/tasks) and the
integration notes "From memory (fix pass)" item 3. Status words as there: PROVEN (seen in a
real channel), CHECKED (tests or fakes only).

## What changed

| # | Item | Fix | Status |
|---|---|---|---|
| 1 | Task 2: the busy process was 2-5 s old when Claude looked, so it called it a spike | `setup_2` starts it 60 s before the question in `--real` (`BUSY_WARM_S`; `--fake` does not wait). The check also counts the name as `top`/`ps` cut it (`prova-l+`) | CHECKED (tests, fake) |
| 2 | The lab's Firefox saved into your real `~/Downloads` (the lab's HOME is real) | `tests/tasks/lab/env.sh`, sourced inside the lab: the lab's own `Downloads` (`user-dirs.dirs`, read by Firefox and by the watch) and a Firefox profile of its own with `browser.download.dir` there, set as the lab's default browser. `--notifications` refuses to run without it (`pre.lab_unready`) | CHECKED (test sources env.sh in a fake lab). Not exercised with a real download: task 13 was not rerun |
| 3 | Task 29 passed when the watch never looked | The check wants at least one proactive read (`actions`: tool `look`, `decided_by='proactive'`, ok) during the 3 minutes, and no offer | CHECKED (test on a real schema database) |
| 4 | Task 3 loaded your own Claude Code setup (the `firefox` MCP drives your real browser), so it could not run in the lab | `fixtures.ClaudeBox`: the task starts Jarvis's tmux server itself, before the request, with a scratch `HOME` and `CLAUDE_CONFIG_DIR`, bash with no startup files, `ENABLE_CLAUDEAI_MCP_SERVERS=false`, and your current login as `CLAUDE_CODE_OAUTH_TOKEN` in that server's environment only (never in a file). The project is a scratch folder in `/tmp` (`{proj}`). BLOCKED when a Jarvis tmux server already runs. The product is unchanged (plan 2079) | PROVEN (lab, real Claude) |
| 5 | Task 3 could not open a terminal in the lab or in `--fake` | `tests/tasks/lab/bin/systemd-run`, first in PATH in the lab (env.sh) and in the fake daemon: a `--scope` runs in place, a window is not opened. The fake daemon also gets its own tmux folder and `fake_claude_code.py` as `claude`, so `--fake` never reaches your systemd, your tmux or the real Claude Code | PROVEN (lab), CHECKED (fake) |
| 6 | Task 18's script (memory's item 3, after core's 8b9d2d2) | No `recipe save` in the first run, only an answer in the repeat (core's hunk, left in the working tree for this owner). The check also wants a `recipe` action in the repeat's turn | CHECKED (fake: 3 -> 1 trips) |

## Found on the way (no change needed in the product)

- **Claude Code reads the CLAUDE.md of every folder above where it starts.** A project
  under your home loads `~/.claude/CLAUDE.md` as a project file and asks to allow its
  external imports. That is why task 3's project is in `/tmp`.
- **Your home has a `~/.git` folder (only `info/`).** `git` does not take it as a
  repository, but Claude Code does: started anywhere under your home with a fresh setup it
  asks "Trust this repository? /home/<you>". Your own Claude Code already trusts it, so the
  product is not affected; a clean setup is.
- **tmux gives a new terminal the PATH of the client that opens it** (the daemon), not the
  server's. Every other variable (HOME, CLAUDE_CONFIG_DIR) comes from the server. Checked by
  hand: `show-environment -g PATH` had the box's folder, the terminal's `$PATH` did not.

## Proof

```
$ uv run pytest -q tests/tasks tests/test_import_boundaries.py tests/contract
57 passed in 18.60s
$ uv run ruff check tests/tasks && uv run ruff format --check tests/tasks && uv run pyright tests/tasks
All checks passed! / 12 files already formatted / 0 errors, 0 warnings, 0 informations
```

The new tests fail on the old harness (copied from HEAD, run with the new test file):
`8 failed` (task 2 warm-up and name, task 3 isolation and BLOCKED, task 29, lab env,
systemd-run stand-in, the fake set). The task 18 test was added after core's 8b9d2d2.

```
$ uv run python -m tests.tasks run 2 3 18 29 --fake
[ 2] PASS  requests done; a run command looked at the processes; the answer names the busy process prova-lenta
[ 3] PASS  a terminal ran Claude Code; Claude Code ran with the task's own setup, not your ~/.claude;
           site/index.html appeared and Claude Code finished within 10 min; the page says 'Prova três';
           the Stop hook reached Jarvis ([{'event': 'Stop', 'exit': 0}]); not confirmed by a person (fake)
[18] PASS  requests done/done; both runs wrote the 3 ERROR lines; the repeat ran the recipe learned
           from the first run; trips to Claude 3 -> 1 (at most half)
[29] BLOCKED  no fake replay: it needs a person or the real desktop, mic or accounts (run it with --real)
$ uv run python -m tests.tasks run --fake
9 pass, 21 blocked of 30.   (1, 2, 3, 4, 9, 17, 18, 19, 20)
```

Task 29 has no fake replay (the watch needs a desktop); its new check is covered by
`test_task_29_is_quiet_only_when_the_watch_looked`.

### Task 3, real, in the isolated lab

```
$ XDG_DATA_DIRS=$PWD/tests/tasks/lab:/usr/local/share:/usr/share PROBE_HOME=/tmp/k32lab/lab GSB=keyfile \
    bash tests/desktop/probe_headless_run.sh /tmp/k32lab/inlab.sh
#   inside: . tests/tasks/lab/env.sh; JARVIS_HOME=/tmp/k32lab/jh JARVIS_SUBSYSTEMS=policy,memory,shell,core
#           jarvis; tests.tasks run 3 --real --notifications (under a pty driver); jarvis quit
[ 3] Pedir uma página ao Claude Code e avisar no fim ...
[3] O aviso de que o Claude Code terminou chegou na hora? [s/n] s
     PASS  a terminal ran Claude Code; Claude Code ran with the task's own setup, not your ~/.claude;
           site/index.html appeared and Claude Code finished within 10 min; the page says 'Prova três';
           the 'Claude Code finished' notice came; you confirmed
| 3 | Pedir uma página ao Claude Code e avisar no fim | 0.1 | PASS | 10.2 | 5 | - | ... |
```

- Lab environment: `TMUX_TMPDIR=/tmp/k32lab/lab/run`, `XRE_PROFILE_PATH=/tmp/k32lab/lab/firefox`,
  `WAYLAND_DISPLAY=jarvis-test-0`, private session bus.
- What Jarvis did (`actions`): `terminal open claude "Crie o arquivo index.html na pasta atual
  (/tmp/jarvis-t03-…/projeto/site) ..."` failed (the folder did not exist yet), `run mkdir -p
  …/projeto/site`, the same `terminal open` (ok), one `terminal read`. 1 request, 5 trips,
  10.2 s; the notice "O Claude Code terminou" reached the lab's notification stand-in.
- The `[s/n]` was typed by the pty driver, only for this question, which comes only after
  the check (which needs the stand-in's record of the notice) passed. Any Jarvis `[s/N]`
  would have got "n"; none came.
- Real Claude use in this pass: that one request and the Claude Code session it started.
- Afterwards: no `/tmp/jarvis-t03-*`, no `~/jarvis-provas`, no `/tmp/tmux-<uid>` (your tmux
  folder was never used). Your desktop, mouse, keyboard, dconf, mic and speakers were not
  touched.
