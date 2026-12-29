# Shell fix pass after the acceptance run (tasks 1 and 2, run outcome)

Date: 2026-12-28. Status words: PROVEN (seen in a real channel), CHECKED (tests or fakes only).

## What was wrong and what changed

| # | Problem (acceptance.md) | Root cause | Fix |
|---|---|---|---|
| 1 | Task 2: a busy PC reported as idle | Only a line that was one system query or one `query \| filters` pipe ran outside the box. A list such as `uptime; top -bn2 ...; ps ...` ran whole in the read box, whose `--unshare-pid` shows only the box's processes. Also `top -bn1` (joined flags) never counted as a query: the list wanted a separate `-b` | `commands.system_units` splits a read-only line into its pipelines; `ShellImpl._run_units` runs each one that starts with a system query outside the box (the rest of its pipe stays in the box) and the others in the box, with bash's `;` `&&` `\|\|` rules and one time limit. Lines that change shell state (`cd`, variables, `exit`...), background or groups still run whole in the box. `uptime`, `free`, `vmstat`, `iostat`, `df` joined the fixed list (they only read /proc). `top` needs batch mode and a count in any form (`-bn1`, `-b -n 1`). Output still passes through the secret filter (`tools/run.py` `filtered`) |
| 2 | Task 1: the search found nothing | Not the box: home is visible read-only and `grep -r`/`find` over it work (reproduced below). GNU grep 3.12 with `--exclude-dir='.*'` also skips the start folder `.`, so `grep -r x . --exclude-dir='.*'` searches nothing and exits 1 in 0.0 s | `commands.grep_skips_start` spots that shape; the box result then carries a hint: search from the full path or use `--exclude-dir='.?*'`. The command itself is not rewritten |
| 3 | `run` logged ok for a non-zero exit | `tools/run.py` returned `ok(...)` for any finished command | Non-zero exit returns `fail("the command exited with code N", ..., text="exit: N\n<output>")`, so the Outcome is ok=False and Claude still gets the output. Callers that read `result.ok` (voice direct commands, policy's undo step) now see the failure too |

## Proof

Reproduced first, in the real read box (bwrap on this PC, `/tmp/shellfix/repro.py`):

```
$ uptime; top -bn1 | head -12; ps -eo comm,%cpu --sort=-%cpu | head -5     (old code)
Tarefas:   4 total ...   1 user ... bwrap / 2 bash / 4 top          <- only the box
$ grep -rIil 'fub[aá]' . --exclude-dir='.*'                               -> exit 1, no output
$ grep -rIil 'fub[aá]' /tmp/shellfix-fx.m7nj --exclude-dir='.*'           -> exit 0, notas/cozinha-2025-03.txt
$ find /tmp/shellfix-fx.m7nj -iname '*cozinha*'                           -> exit 0, found
```

After the fix, through `ShellImpl.run` (`/tmp/shellfix/repro2.py`): the same list shows
`Tarefas: 661 total` and the whole system's top processes; the grep ends with
`hint: --exclude-dir also skipped the start folder '.', ...`.

Tests (each new one fails on the old code: `3 failed` for the backend ones, ImportError for
the command ones):

```
$ uv run pytest -q tests/unit/shell                        -> 196 passed
$ uv run pytest -q tests/unit/shell tests/unit/test_tools.py tests/unit/policy tests/unit/voice \
    tests/tasks tests/contract tests/test_import_boundaries.py -m "not desktop and not audio"  -> 513 passed
$ uv run pytest -q tests/unit/test_i18n_errors.py tests/unit/core                       -> 112 passed
$ uv run ruff check / ruff format --check / pyright on shell, tools/run.py, tests/unit/shell -> clean
```

Harness, `--fake`: `run 1 2 --fake` -> 2 pass of 2.

Harness, `--real` (PROVEN): isolated daemon `JARVIS_HOME=/tmp/shellfix-home`,
`JARVIS_SUBSYSTEMS=policy,memory,shell,integrations.vault,core`, real Claude (Sonnet).
2 real requests.

```
$ python -m tests.tasks run 1 --real
[ 1] PASS  requests done; a run command searched; the answer names cozinha-2025-03.txt   (3 trips)
$ python -m tests.tasks run 2 --real
[ 2] PASS  requests done; a run command looked at the processes; the answer names the busy process prova-lenta   (3.9 s, 2 trips)
```

Task 2's command was the same shape that failed before:
`uptime; free -h | head -3; ps aux --sort=-%cpu | head -8 | cut -c1-150; ps aux --sort=-%mem | head -6 | cut -c1-150`.
Answer: "O maior consumo agora é um processo chamado prova-lenta ... usa 100% de um núcleo".

Fixture note: the harness's `busy_process` symlinks `prova-lenta` to `/usr/bin/yes`. On this
PC `yes` is uutils coreutils, which refuses a renamed link ("Security violation: Requested
utility `prova-lenta` does not match executable name") and exits at once, so the fixture
starts nothing. For the real run of task 2 a copy of `/bin/bash` named `prova-lenta` ran
`while :; do :; done` (stopped afterwards). Request filed in `docs/dev/requests/integration.md`.
