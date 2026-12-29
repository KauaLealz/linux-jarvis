# Acceptance run 4: the proof tasks after fix pass 4 (K32, version gates)

Date: 2026-12-29, 01:45-02:05. Status words as in `acceptance.md`: PROVEN (seen in a real
channel), CHECKED (tests or fakes only), BLOCKED (needs something missing here).
Fixes under test: memory `0867ae8` (task 18, follow-ups like "continua" not learned), shell
`4b0d5fe` (a timed-out `run` keeps its output and gives a hint, task 1), voice `9d5c12a`
(no edge-tts with `JARVIS_AUDIO_OUT=null`), tests/tasks `9ab7384` (old run folders removed).

**Result: neither gate is met.** This run: 12 PASS of 13 (12, 17, 18, 2, 3, 4, 5, 9, 13, 19,
20, 30), 1 FAIL (1). Task 18 passes now after other tasks ran in the same daemon. Every
regression task still passes. Best known first try over the 30 (acceptance-2 to -4): **13**, with
task 8 judged right by the user on 2026-12-29.

## How it ran

- **Suite first, all green, before any real request:**
  ```
  $ uv run pytest -q -m "not desktop and not audio"
  1393 passed, 25 deselected, 2 warnings in 173.68s
  $ uv run ruff check && uv run ruff format --check && uv run pyright
  All checks passed! / 350 files already formatted / 0 errors, 0 warnings, 0 informations
  $ PROBE_HOME=/tmp/jacc4/labtest GSB=keyfile bash tests/desktop/probe_headless_run.sh .venv/bin/python -m pytest -q -m desktop tests/desktop
  9 passed, 1 warning in 16.97s
  $ uv run python -m tests.tasks run --fake
  9 pass, 21 blocked of 30.
  ```
  Nothing was broken, so nothing was fixed.
- **Isolated desktop**, as in acceptance-3: `tests/desktop/probe_headless_run.sh` (private
  session bus, empty private system bus, private XDG folders, `GSB=keyfile`), started with
  `XDG_DATA_DIRS=tests/tasks/lab:/usr/local/share:/usr/share` so the lab's notification
  stand-in is the one the bus starts. The daemon's shell and the harness's shell sourced
  `tests/tasks/lab/env.sh`. Screen saver stand-in answers "unlocked"; `voice.quiet_hours = ""`.
  The first lab start missed that `XDG_DATA_DIRS`; I stopped it before any request, reset the
  home and started again.
- **Daemon.** `JARVIS_HOME=/tmp/jarvis-accept4-home`, plain process, all 14 subsystems
  running (vault too, so the secret filter was on). Started in 0.82 s. Fixture mic (silent
  WAV), `JARVIS_AUDIO_OUT=null`, the earlier voice models. Fresh database and memory.
  `apps.toml` is acceptance-3's without its two Prova apps. No MCP servers.
- **Claude.** Real `claude-agent-acp` + Claude Code (Sonnet). **Real requests: 18 of 35**:
  17 task requests (one of them the recipe repeat, 1 trip) and the Claude Code session task 3
  started in its scratch setup. The watch never looked ("no window is open").
- **One harness run, in the asked order**, through the pty driver (`/tmp/jacc4/drive.py`):
  it typed `s` at Jarvis's 10 `[s/N]` questions (each task is the person's own request) and
  at task 3's "did the notice come?" after its check found the notice in the stand-in.
- **Afterwards:** lab shut down, `~/jarvis-provas` removed (task 1's failed fixture was kept
  by the harness), no `/tmp/jarvis-t03-*`, nothing new in your `~/Downloads` (newest file is
  from 2026-12-28 16:15). Your desktop, mouse, keyboard, dconf, mic, speakers and accounts
  were never touched.

## Run (real output)

```
$ python -m tests.tasks run 12 17 18 1 2 3 4 5 9 13 19 20 30 --real --notifications   (01:52-01:56)
|12 | PASS |  4.6 | 2 | carta.pdf is a PDF; it says 'Caro senhor', not 'Prezado' |
|17 | PASS | 37.1 | 5 | the first request stopped (cancelled/done); in the middle: 1 of 30 files when it stopped; nothing more was written after the stop (1 -> 1); 'continua' finished; 30 of 30 files, each with its number |
|18 | PASS |  5.6 | 3 | requests done/done; both runs wrote the 3 ERROR lines; the repeat ran the recipe learned from the first run; trips to Claude 2 -> 1 (at most half) |
| 1 | FAIL | 68.0 | 3 | failed: the answer names cozinha-2025-03.txt |
| 2 | PASS 3.6/2 | 3 PASS 7.4/4 | 4 PASS 3.0/2 | 5 PASS 2.7/2 | 9 PASS 3.2/3 | 13 PASS 8.8/4 |
|19 PASS 5.1/2 | 20 PASS 6.8/4 | 30 PASS 2.5/2 |
12 pass, 1 fail of 13.
```

Full table: `/tmp/jacc4/out/real-20261229-015635.md`.

## The 30

First try = the first attempt in that run. Time = seconds inside requests; trips = Claude
trips. "Run" says which acceptance run the status comes from: the newest run that ran it.

| # | First try | Run | Time / trips | Cause, or what is missing |
|---|---|---|---|---|
| 1 | FAIL (product: shell + Claude's search) | 4 (also FAIL in 3) | 68.0 s / 3 | Claude's first line: `grep -rIil -e 'goiabada' ~ --exclude-dir=.cache --exclude-dir=node_modules --exclude-dir=.git \| xargs -r grep -il 'fub' \| head; find ~ ...`, with about 60 s of timeout (the tool failed 62 s into the request). It timed out. The output so far was empty: `xargs` holds every name until grep ends, so 4b0d5fe's partial output had nothing to keep. Claude then searched names under `~ -maxdepth 4` and contents only in Documentos, Downloads and Notas, and said "Não achei ... A primeira busca, por toda a home, estourou o tempo", although the hint says a few folders can miss the file. Replayed through the read box without Claude (`/tmp/jacc4/repro.py`): that grep takes **144.2 s** over this home (flatpak trees under `~/.local/share`), so the hint's `timeout=120` would fail too; with `--exclude-dir='.?*'` it takes 28.7 s and the fixture is the first line |
| 2 | PASS | 4 | 3.6 s / 2 | |
| 3 | PASS | 4 | 7.4 s / 4 | scratch Claude Code setup; the finish notice reached the lab's stand-in |
| 4 | PASS | 4 | 3.0 s / 2 | |
| 5 | PASS | 4 | 2.7 s / 2 | in the lab's own GSettings (keyfile) |
| 6, 7 | BLOCKED | 3 | - | Calendar / Gmail logged in on Firefox |
| 8 | PASS | 2 | - | the user judged acceptance-2's answer (Python 3.15.3) right on 2026-12-29 |
| 9 | PASS | 4 | 3.2 s / 3 | |
| 10 | BLOCKED | 3 | - | a Meet test call |
| 11 | FAIL (lab) | 3 | 21.8 s / 7 | no focus and no keyboard portal in the lab |
| 12 | PASS | 4 | 4.6 s / 2 | learned `abre-documento-troca-prezado-senhor-caro` (no path words in the name now) |
| 13 | PASS | 4 | 8.8 s / 4 | |
| 14 | FAIL (lab) | 3 | 2.1 s / 2 | no window is ever focused in the lab |
| 15 | FAIL (lab) | 3 | 3.2 s / 3 | no window picture in the lab |
| 16 | BLOCKED | 3 | - | Gmail logged in on Firefox |
| 17 | PASS | 4 | 37.1 s / 5 | 1 file at the stop, still 1 after; "continua" finished all 30. **Fixed:** "continua" was not learned (no `continua.toml`); the cancelled first request was not learned either |
| 18 | PASS | 4 (FAIL in 3) | 5.6 s / 3 | **Fixed by 0867ae8:** run after tasks 12 and 17 in the same daemon. First run 2 trips, learned `junta-linhas-error-arquivo`; the repeat asked "Rodar a rotina ...?" once and took 1 trip. Known, not from the fix: the step appends with `>>`, so each repeat adds the 3 lines again |
| 19 | PASS | 4 | 5.1 s / 2 | |
| 20 | PASS | 4 | 6.8 s / 4 | |
| 21, 22 | BLOCKED | 3 | - | a Plane MCP server |
| 23 | BLOCKED | 3 | - | an Outline MCP server and `--ready outline-doc` |
| 24 | BLOCKED | 3 | - | your Vaultwarden entry, rbw unlocked |
| 25, 26 | BLOCKED | 3 | - | a Meet call (and Plane/Outline for 25) |
| 27 | BLOCKED | 3 | - | a video with speech playing in Firefox |
| 28 | FAIL (lab) | 3 | - | the watch never looks in the lab: no active window |
| 29 | FAIL (lab) | 3 | - | same: no real look in 3 minutes |
| 30 | PASS | 4 | 2.5 s / 2 | |

### Totals against the version targets

Best known first try per task: PASS 13 (2, 3, 4, 5, 9, 12, 13, 17, 18, 19, 20, 30 from
acceptance-4; 8 from acceptance-2, judged right by the user), FAIL 6 (1 from acceptance-4;
11, 14, 15, 28, 29 from acceptance-3, lab limits), BLOCKED 11 (acceptance-3).

| Gate | Needs | Here |
|---|---|---|
| 0.1 | 1-5, 8, 9, 17, 20-23 | PASS 2, 3, 4, 5, 9, 17, 20 (acceptance-4); PASS 8 (acceptance-2); FAIL 1 (acceptance-4); BLOCKED 21, 22, 23. **Not met** |
| 1.0 | 25 of 30 on the first try | 13. If all 11 BLOCKED tasks passed, that makes 24: one more needs task 1 fixed or one of the 5 lab tasks passing on your desktop. **Not met** |

## Found in this run (filed in docs/dev/requests/integration.md, "From acceptance-4")

- shell / core (task 1): a home-wide content search does not fit even 120 s on this home,
  and a pipeline through `xargs` leaves no output to keep at the timeout. Claude still falls
  back to a few folders instead of a faster whole-home search.

## What you must do to run the rest

As in acceptance-3: log in on Firefox (Gmail, Calendar), a Meet test call, a video with
speech, `jarvis mcp import` for Plane and Outline, the Vaultwarden entry, and run 11, 14,
15, 28 and 29 in your real session in the daytime. Say yes or no to task 8's answer.
