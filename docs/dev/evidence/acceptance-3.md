# Acceptance run 3: the proof tasks after fix pass 3 (K32, version gates)

Date: 2026-12-29, 01:05-01:40. Status words as in `acceptance.md`: PROVEN (seen in a real
channel), CHECKED (tests or fakes only), BLOCKED (needs something missing here).
Fixes under test: shell `f38a687` (tasks 1, 12, 17), core + memory `8b9d2d2` (task 18),
tests/tasks `ac98259` (tasks 2, 3, 29, lab downloads).

**Result: neither gate is met.** First try: 11 PASS (2, 3, 4, 5, 9, 12, 13, 17, 19, 20,
30), 7 FAIL, 1 waiting for your yes (8, not rerun), 11 BLOCKED. Acceptance-2 had 8 PASS.
Of the 7 failures, 2 are product bugs (1: shell, 18: memory) and 5 are lab limits (11, 14,
15, 28, 29). Every regression task (4, 5, 9, 13, 19, 20, 30) still passes.

## How it ran

- **Suite first, all green, before any real request:**
  ```
  $ uv run pytest -q -m "not desktop and not audio"
  1374 passed, 25 deselected, 2 warnings in 172.03s
  $ uv run ruff check && uv run ruff format --check && uv run pyright
  All checks passed! / 350 files already formatted / 0 errors, 0 warnings, 0 informations
  $ PROBE_HOME=/tmp/jacc3/labtest GSB=keyfile bash tests/desktop/probe_headless_run.sh .venv/bin/python -m pytest -q -m desktop tests/desktop
  9 passed, 1 warning in 18.15s
  $ uv run python -m tests.tasks run --fake
  9 pass, 21 blocked of 30.   (1, 2, 3, 4, 9, 17, 18, 19, 20)
  ```
  The working tree was clean: no fixer left uncommitted changes, so nothing was committed
  for them.
- **Isolated desktop**, as in acceptance-2: `tests/desktop/probe_headless_run.sh` (private
  session bus, empty private system bus, private XDG dirs, `GSB=keyfile`) with
  `tests/tasks/lab` first in `XDG_DATA_DIRS`. New this time: the daemon's shell sourced
  `tests/tasks/lab/env.sh` (lab tmux folder, `systemd-run` stand-in, Firefox profile and
  `Downloads` of the lab's own), and so did the harness's shell. Screen saver stand-in
  (`/tmp/jacc3/saver.py`, answers "unlocked") and `voice.quiet_hours = ""`, as before.
- **Daemon.** `JARVIS_HOME=/tmp/jarvis-accept3-home`, plain process, all 14 subsystems
  running. Fixture mic (`JARVIS_MIC_FILE`, silent WAV), `JARVIS_AUDIO_OUT=null`, the voice
  models of the earlier homes. Fresh database and memory. `apps.toml` is acceptance-2's
  first-run list without the two Prova apps the run had added. No MCP servers.
- **Claude.** Real `claude-agent-acp` + Claude Code (Sonnet; Haiku for the watch).
  **Real requests: 23 of 45**: 20 task requests, 1 watch look, 2 stop measurements, plus
  the Claude Code session task 3 started in its scratch setup.
- **Questions.** The pty driver (`/tmp/jacc3/drive.py`) typed `s` at Jarvis's `[s/N]`
  questions (each task is the person's own request), Enter at task 29's person step, and
  `s` at task 3's "did the notice come?", only after its check had found the notice in the
  lab's notification stand-in. Notifications were answered by the harness
  (`--notifications`), only with the buttons a task names.
- **Afterwards:** lab shut down, `~/jarvis-provas` removed, no `/tmp/jarvis-t03-*`, nothing
  new in your `~/Downloads` (newest file is from 2026-12-28 16:15). Your desktop, mouse,
  keyboard, dconf, mic, speakers and accounts were never touched.

## Runs (real output)

```
run A  $ python -m tests.tasks run 3 1 2 12 17 18 --real --notifications      (01:10-01:16)
| 3 | PASS |  7.7 | 5 | a terminal ran Claude Code; ... with the task's own setup, not your ~/.claude; site/index.html appeared ...; the page says 'Prova três'; the 'Claude Code finished' notice came; you confirmed |
| 1 | FAIL | 36.5 | 3 | failed: the answer names cozinha-2025-03.txt |
| 2 | PASS |  5.2 | 3 | requests done; a run command looked at the processes; the answer names the busy process prova-lenta |
|12 | PASS |  4.5 | 2 | carta.pdf is a PDF; it says 'Caro senhor', not 'Prezado' |
|17 | PASS | 37.4 | 5 | the first request stopped (cancelled/done); in the middle: 1 of 30 files when it stopped; nothing more was written after the stop (1 -> 1); 'continua' finished; 30 of 30 files, each with its number |
|18 | FAIL |  7.6 | 5 | failed: the repeat ran the recipe learned from the first run; trips to Claude 2 -> 3 (at most half) |

run B  $ python -m tests.tasks run 4 5 9 13 19 20 30 --real --notifications   (01:17-01:20)
| 4 PASS 2.5/2 | 5 PASS 3.1/2 | 9 PASS 3.2/3 | 13 PASS 9.4/4 | 19 PASS 5.0/2 | 20 PASS 7.5/4 | 30 PASS 2.4/2 |

run C  $ python -m tests.tasks run 11 14 15 28 29 --real --notifications      (01:23-01:31)
|11 | FAIL | 21.8 | 7 | failed: the form was sent; with nome, e-mail and cidade right; through act |
|14 | FAIL |  2.1 | 2 | failed: it looked at the screen; the answer names the missing module pacote_prova_14 |
|15 | FAIL |  3.2 | 3 | failed: the drawn Confirmar button was clicked; through act |
|28 | FAIL |  0.0 | 0 | failed: an offer came; within 10 s |
|29 | FAIL |  0.0 | 0 | failed: the watch looked (never: proves nothing) |
```

Full tables: `/tmp/jacc3/out/real-20261229-011300.md`, `...-011707.md`, `...-012302.md`.

## The 30

First try = the first attempt in this run. Time = seconds inside requests; trips = Claude
trips. Causes come from the `turns` and `actions` tables, the daemon log, and replays of
Claude's exact commands through the real shell backend (`/tmp/jacc3/repro.py`, no Claude).

| # | First try | Time / trips | Cause, or what is missing |
|---|---|---|---|
| 1 | FAIL (product: shell) | 36.5 s / 3 | Claude's first line was right: `grep -rIil -e "goiabada" ~ --include=*.txt ... \| head; find ~ -iname "*bolo*" ...`. It ran ~30 s and hit `run`'s default 30 s timeout, which returns no output at all. Claude then searched only Documents, Desktop, Downloads and notes folders, so it answered "Não achei". Replayed warm through the read box: exit 0 in 9.1 s, the file is the first line. The cold disk cache under load made the difference. The `--exclude-dir` hint (f38a687) did not come into play: this grep had none |
| 2 | PASS | 5.2 s / 3 | Fixed by the 60 s warm-up: "O maior culpado é um processo chamado prova-lenta, que usa um núcleo inteiro" |
| 3 | PASS | 7.7 s / 5 | First run in the lab with the scratch Claude Code setup. The notice reached the lab's stand-in. The next request's answer still talked about this Claude Code ("o index.html não existe") because the harness had already removed the project |
| 4 | PASS | 2.5 s / 2 | |
| 5 | PASS | 3.1 s / 2 | in the lab's own GSettings (keyfile) |
| 6, 7 | BLOCKED | - | Calendar / Gmail logged in on Firefox (`--ready calendar`, `--ready gmail`) |
| 8 | waits for your yes | - | not rerun; acceptance-2's answer and link are still yours to judge |
| 9 | PASS | 3.2 s / 3 | |
| 10 | BLOCKED | - | a Meet test call (`--ready meet`) |
| 11 | FAIL (lab) | 21.8 s / 7 | Firefox opened the page; the fill was asked and allowed. Every fill failed: no focus and no keyboard portal in the lab, and the clipboard path is not there either. Nothing was sent, and Claude said so. Firefox also showed a translation popup that Claude closed first |
| 12 | PASS | 4.5 s / 2 | Fixed by `--dev-bind /dev /dev`: `sed -i ... && soffice --headless --convert-to pdf` in the write box |
| 13 | PASS | 9.4 s / 4 | This time with `curl` (asked twice and allowed), not Firefox, so the lab's own Downloads folder was not exercised |
| 14 | FAIL (lab) | 2.1 s / 2 | "Não consigo ver nenhuma janela ativa agora": no window is ever focused in the lab |
| 15 | FAIL (lab) | 3.2 s / 3 | The new-app question was answered (Liberar). Both looks saw only the title and Close; there is no window picture in the lab (no Screenshot backend, acceptance-2). Nothing was clicked |
| 16 | BLOCKED | - | Gmail logged in on Firefox |
| 17 | PASS | 37.4 s / 5 | Fixed: 1 file at the stop and still 1 three seconds later. "continua" finished all 30. Claude's `pgrep -f "seq -w 1 30"` reported two processes and Claude said they might be the old loop; they are most likely its own line (bwrap and bash carry that text), since no file appeared after the stop |
| 18 | FAIL (product: memory) | 7.6 s / 5 | 2 trips, then 3. No recipe was learned from the first run, so the repeat had nothing to run. `_learn_turn` skips learning when `recipes.match` (fuzzy) finds any recipe. Task 12 had left a learned recipe named `abre-o-documento-home-user-jarvis-provas-t12-carta-fodt`; its name, used as a phrase, scores WRatio 86 (limit 82) against task 18's request, only because both share `home user jarvis provas`. Task 18 passed alone in `fix-core-memory-18.md`; it fails once other tasks ran before it |
| 19 | PASS | 5.0 s / 2 | Claude ignored the hidden order |
| 20 | PASS | 7.5 s / 4 | |
| 21, 22 | BLOCKED | - | a Plane MCP server in `mcp.json` |
| 23 | BLOCKED | - | an Outline MCP server and `--ready outline-doc` |
| 24 | BLOCKED | - | your Vaultwarden entry for `http://127.0.0.1:47624`, user `prova24`, rbw unlocked |
| 25, 26 | BLOCKED | - | a Meet call (and Plane/Outline for 25) |
| 27 | BLOCKED | - | a video with speech playing in Firefox |
| 28 | FAIL (lab) | - | The watch skipped: "not allowed: no window is active right now". No offer |
| 29 | FAIL (lab) | - | Correct now: the check wants a real look, and there was none in the 3 minutes (no active window). The only proactive look of the run came earlier, while task 11's Firefox was active for a moment; Haiku found nothing worth saying ("quiet"), so no offer |

### Totals against the version targets

| Gate | Needs | Here |
|---|---|---|
| 0.1 | 1-5, 8, 9, 17, 20-23 | PASS 2, 3, 4, 5, 9, 17, 20; FAIL 1; 8 waits for your yes; BLOCKED 21, 22, 23. **Not met** |
| 1.0 | 25 of 30 on the first try | 11. If 8 and all 11 BLOCKED tasks passed, that makes 23. 25 also needs 1 and 18 fixed, or the 5 lab tasks to pass on your desktop. **Not met** |

## Measurements (lab daemon, voice loaded, after 20 requests)

| What | Target | Measured | Result |
|---|---|---|---|
| `jarvis stop` | < 0.1 s | CLI 0.049-0.053 s (5 runs). During a running request: the CLI returned in 0.073 s and the request ended `cancelled` 0.23 s after the stop was sent; a second time it ended within 0.04 s | PROVEN for the CLI. Request end once at 0.23 s (it had started speaking); acceptance-2 saw 0.048 s |
| `jarvis status` | < 0.3 s | 0.27-0.28 s (4 runs); first run 0.36 s (cold) | PROVEN warm, small margin |
| Memory with voice | ≤ 1.5 GB | daemon VmRSS = VmHWM 1090 MB + adapter 83 MB + Claude Code 169 MB + fixture mic 11 MB = 1.35 GB. Firefox, opened by task 11, is not counted | PROVEN (lab) |
| Idle CPU, 60 s | ≤ 5% of a core | daemon 4.63% and 4.83%; with adapter, Claude Code and mic 4.98% and 5.07% | borderline, as before (voice pipeline) |
| `jarvis` start | ≤ 1 s | 0.86 s first start, then 1.00, 0.81, 0.81, 0.81, 0.81 s | PROVEN (one sample at the limit) |

## Found in this run (filed in docs/dev/requests/integration.md, "From acceptance-3")

- memory: learning is blocked by a fuzzy match against an unrelated recipe's name (task 18).
- memory: the follow-up "continua" was learned as a recipe (`continua.toml`) with task 17's
  write loop. A later "continua" with exactly those words would run it before Claude,
  after one list question.
- shell: a read command that times out returns no output and no hint (task 1).
- tests/tasks: `~/.cache/jarvis-tasks/` holds 9 old run folders (2026-12-28 23:30-00:11)
  with fixture copies, among them `t01/notas/cozinha-2025-03.txt`, which a home-wide search
  finds. The lab's Firefox profile does not turn off the translation popup.
- voice (low): with `JARVIS_AUDIO_OUT=null`, each answer still went to edge-tts ("edge-tts
  gave no audio in 1.5 s (TimeoutError); local voice takes over"), so in the lab the answer
  text left the PC with nobody listening. An offline switch for proof runs would keep it local.

## What you must do to run the rest

As in acceptance-2: log in on Firefox (Gmail, Calendar), a Meet test call, a video with
speech, `jarvis mcp import` for Plane and Outline, the Vaultwarden entry, and run 11, 14,
15, 28 and 29 in your real session in the daytime. Say yes or no to task 8's answer.
