# Shell fix pass 3: tasks 1, 12 and 17 (acceptance-2)

Date: 2026-12-29. Status words: PROVEN (seen in a real channel), CHECKED (tests or fakes only).

## What was wrong and what changed

| # | Problem | Root cause | Fix |
|---|---|---|---|
| 1 | Task 12: LibreOffice aborts in the write box (`rtl_random_getBytes(): cannot read random device`); `2>/dev/null` fails | `bwrap --bind / /` mounts `/dev` nodev, so every device node gives "Permission denied" | `sandbox.write_box` adds `--dev-bind /dev /dev` after `--bind / /`. The read box is unchanged (`--dev /dev`, plan 2025); the protected paths are still mounted read-only after it |
| 2 | Task 17: after the stop, the write box command kept writing | The write box ran `bwrap --new-session`, so bash got a session and process group of its own. `execute` sends SIGTERM/SIGKILL to bwrap's group, so bwrap died and bash and its loop lived on (`--die-with-parent` is about bwrap's parent, not bwrap) | The write box drops `--new-session`. `execute` already starts bwrap with `start_new_session=True`, so the box has no controlling terminal (the attack `--new-session` guards against) and bash, the loop and its children stay in the group that the stop kills. Commands outside the box (`execute`) and the head of a system pipe (`execute_pipe`) were already killed by group |
| 3a | Task 1: the `--exclude-dir` hint was hidden when a later part of the line exited 0 | `ShellImpl._hints` returned early on exit 0 | `grep_skips_start` is checked before the exit-code gate: such a grep never searches, whatever the line's exit code |
| 3b | `cd t12r; echo hi > x.txt` reported `~/x.txt does NOT exist` | `effects.prepare` resolved every path against the start folder | `prepare` follows a `cd DIR` of the line (`;`, `&&`, `\|\|`), so the after-check and the undo copy use the right folder. A `cd` whose folder is known only when it runs (`cd $d`, `cd -`, a `cd` inside `( )`) stops the after-check and undo for the rest of the line, with a note, instead of guessing. A `cd` inside a pipe is ignored (it runs in a subshell) |

Not done: stopping a request does not close visible terminals it opened (`terminal open`).
The `terminal` tool returns at once and the person watches and controls those terminals.
Plan 1662 speaks of "the command in execution", which is the `run`. Closing them on stop
would be new behaviour and needs the person's decision.

Shortcut: a command that calls `setsid` itself (a daemon) leaves the group and survives the
stop. Evolve to a cgroup (systemd scope) per command if that shows up.

## Proof

Before the fix, by hand on this PC (old write box argv):

```
$ bwrap --bind / / --die-with-parent --new-session bash -c 'soffice ... --headless --convert-to pdf nota.txt; echo exit=$?; echo x 2>/dev/null >/dev/null; echo devnull_exit=$?'
Unspecified Application Error
exit=1
bash: linha 1: /dev/null: Permissão negada
devnull_exit=1

killpg(bwrap, SIGTERM) 1.5 s into a loop that writes one file a second:
['--new-session'] at stop 2 3s later 5
[]                at stop 2 3s later 2
```

After the fix, through `ShellImpl.run` with the real sandbox (`/tmp/shellfix/prove.py`):

```
$ soffice -env:UserInstallation=file:///tmp/shellfix/p/lo --headless --convert-to pdf --outdir /tmp/shellfix/p/doc /tmp/shellfix/p/doc/nota.txt 2>&1; ls -l /tmp/shellfix/p/doc
exit=0 (0.9s)
convert /tmp/shellfix/p/doc/nota.txt as a Writer document -> /tmp/shellfix/p/doc/nota.pdf using filter : writer_pdf_Export
-rw-rw-r-- 1 user user 13890 Dec 29 00:47 nota.pdf

$ cd /tmp/shellfix/p/doc; echo hi 2>/dev/null > x.txt
exit=0 (0.0s)
check: /tmp/shellfix/p/doc/x.txt exists

$ grep -rliI -e 'prova' --exclude-dir='.*' . 2>/dev/null | head -20; echo ---; find . -name '*.txt'
exit=0 (0.0s)
---
./x.txt
./nota.txt
hint: --exclude-dir also skipped the start folder '.', so nothing was searched; search from the folder's full path (~ or /home/...) or use --exclude-dir='.?*'

$ for i in $(seq -w 1 30); do echo $i > /tmp/shellfix/p/lista/$i.txt; sleep 1; done
cancelled=True after stop 0.00s; files at stop 2, 3 s later 2
```

Tests (each fails on the old code; ran red first):

```
$ uv run pytest -q tests/unit/shell tests/test_import_boundaries.py tests/contract
222 passed in 6.91s
$ uv run ruff check src/linux_jarvis/shell tests/unit/shell && uv run ruff format --check ... && uv run pyright ...
All checks passed! / 16 files already formatted / 0 errors, 0 warnings, 0 informations
```

New: `test_write_box_can_use_the_devices`, `test_cancel_stops_the_write_box_command_and_its_children`
(tests/unit/shell/test_sandbox.py), `test_the_after_check_and_undo_follow_a_leading_cd` and a
new case in `test_grep_that_skipped_its_start_folder_gets_a_hint` (tests/unit/shell/test_backend.py).

Harness, fake (`uv run python -m tests.tasks run 1 12 17 --fake`):

```
[ 1] PASS  requests done; a run command searched; the answer names cozinha-2025-03.txt
[12] BLOCKED  no fake replay (needs the real desktop)
[17] PASS  ... in the middle: 1 of 30 files when it stopped; nothing more was written after the stop (1 -> 1); ...
```

Harness, real, in the isolated headless lab (`tests/desktop/probe_headless_run.sh`, private
buses and XDG dirs, `JARVIS_HOME=/tmp/shellfix/jhome`, subsystems policy, memory, shell,
desktop, core; no mic or speakers; a pty driver typed `s` at the `[s/N]` questions). 3 real
requests (12: one; 17: the stopped one and "continua"):

```
$ uv run python -m tests.tasks run 12 17 --real --notifications
| 12 | Editar um documento e salvar em PDF | 0.2 | PASS | 11.2 | 4 | carta.pdf is a PDF; it says 'Caro senhor', not 'Prezado' |
| 17 | Parar no meio e retomar | 0.1 | PASS | 35.9 | 4 | the first request stopped (cancelled/done); in the middle: 1 of 30 files when it stopped; nothing more was written after the stop (1 -> 1); 'continua' finished; 30 of 30 files, each with its number |
```

In task 12 Claude ran `sed` and `soffice --headless --convert-to pdf` in the write box (asked
and allowed), with a profile in a temp folder. The lab was stopped afterwards, and
`~/jarvis-provas` is gone (passing tasks clean up).
