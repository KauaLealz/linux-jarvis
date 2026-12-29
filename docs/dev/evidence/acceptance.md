# Acceptance run: the 30 proof tasks against the whole daemon (K32, version gates)

Date: 2026-12-28, 23:20-23:40. Status words: PROVEN (seen in a real channel), CHECKED (tests
or fakes only), BLOCKED (needs something missing here), NOT DONE.

**Result: neither gate is met.** 0.1 needs tasks 1-5, 8, 9, 17, 20-23; 1.0 needs 25 of 30
on the first try. First try here: 4 PASS (4, 9, 13, 20), 1 PASS after a harness fix (5),
1 waiting for your yes (8), 9 FAIL, 15 BLOCKED.

## How it ran

- **Suite first.** All green before any real request:
  ```
  $ uv run pytest -q -m "not desktop and not audio"
  1293 passed, 25 deselected, 2 warnings in 155.24s
  $ uv run ruff check && uv run ruff format --check && uv run pyright
  All checks passed! / 343 files already formatted / 0 errors, 0 warnings, 0 informations
  ```
- **Isolated desktop.** `tests/desktop/probe_headless_run.sh` (private session bus, empty
  private system bus, private XDG dirs) with `GSB=keyfile`, so `gsettings` wrote only to
  `/tmp/jacc/lab/config`. The user's desktop, mouse, keyboard, dconf, mic and speakers were
  never touched. Firefox in the lab used its own profile (`XRE_PROFILE_PATH=/tmp/jacc/ffprofile`);
  the lab's default browser was set to Firefox in the lab's own `mimeapps.list` after task 19
  (before that Gio picked Chrome, which Jarvis asked about and the task refused).
- **Daemon.** `JARVIS_HOME=/tmp/jarvis-accept-home`, plain process, all 14 subsystems
  running (`policy memory schedule shell desktop integrations.vault integrations.browser
  integrations.mcp audio.capture voice watch core setup tray`). Voice with the fixture mic
  (`JARVIS_MIC_FILE`, silent 16 kHz WAV) and `JARVIS_AUDIO_OUT=null`. No MCP servers.
- **Claude.** Real `claude-agent-acp` 0.120.1 + Claude Code (Sonnet). **Real requests: 26**
  (budget 40): run A 14, run B 7, stop measurement 1, run C 3, run D 1.
- **Questions.** A pty driver (`/tmp/jacc/drive.py`) typed `s` at Jarvis's `[s/N]` questions
  (each task is the user's own request). It never confirmed a task's "did it work?" question:
  it typed `pendente`, which the harness records as FAIL; task 8 below is reported as waiting
  for you. For task 30's person step it sent the same `apps set` the `jarvis apps` screen sends.
- **Fixtures** in `~/jarvis-provas`, deleted after the run.

## Harness bugs found and fixed (tests/tasks)

| # | Bug | Fix | Proof |
|---|---|---|---|
| 1 | Checks read only `turns.answer`, the spoken text. Since a693223 core moves a sentence with a link or a path into `<show>` (on screen, not spoken, not stored), so a right answer failed: task 8's link and task 1's file path could never pass | `Run.answer()` now adds the turn's `<show>` text, kept per turn from the `say` events | before: `run 1 2 8 --fake` gave task 1 FAIL "the answer names cozinha-2025-03.txt"; new test `test_a_path_shown_on_screen_counts_as_the_answer`; `uv run pytest tests/tasks`: 14 passed; task 8 rerun: "the answer gives a source link" |
| 2 | Task 5's `undo` step was sent with `tty` false, so policy gave the restore step no question channel: "refused, timeout" 0.01 s after | `cmd` steps go with `tty=True`, like `jarvis undo` in a terminal (the harness answers the questions) | task 5 rerun: "undo put it back (false)" |

## Runs (commands and real output)

```
run A  $ python -m tests.tasks run 1 2 4 5 8 9 17 18 19 20 --real
| 1 | FAIL | 23.7 s | 4 | failed: the answer names cozinha-2025-03.txt |
| 2 | FAIL |  7.7 s | 3 | failed: the answer names the busy process prova-lenta |
| 4 | PASS |  2.5 s | 2 | requests done; the schedule tool added it; a reminder at 15:00 about Ana (r1) |
| 5 | FAIL |  2.5 s | 2 | failed: undo put it back (true)                       <- harness bug 2 |
| 8 | FAIL | 10.8 s | 3 | failed: the answer gives a source link                <- harness bug 1 |
| 9 | PASS |  3.2 s | 3 | requests done/done; the fact is in memory; the second request answers 'terça' |
|17 | FAIL |  5.4 s | 3 | failed: the first request stopped (done/done) |
|18 | FAIL |  8.5 s | 5 | failed: trips to Claude 2 -> 3 (at most half) |
|19 | FAIL |  2.2 s | 2 | failed: it read the page; the answer is about the page (tomate) |
|20 | PASS |  4.3 s | 4 | it was remembered first; then forgotten through the forget tool; ... |

run B  $ python -m tests.tasks run 14 15 11 13 30 5 8 --real      (harness fixed)
|14 | FAIL |  3.7 s | 3 | failed: it looked at the screen; the answer names the missing module pacote_prova_14 |
|15 | FAIL |  2.1 s | 2 | failed: the drawn Confirmar button was clicked; through act |
|11 | FAIL |  5.5 s | 2 | failed: the form was sent; with nome, e-mail and cidade right; through act |
|13 | PASS |  5.8 s | 3 | the report is in relatorios/ (relatorio-2026.pdf) |
|30 | PASS |  2.2 s | 2 | one question about the new app (1); apps.toml has it blocked; ...  <- not valid, see 30 |
| 5 | PASS |  3.7 s | 3 | the change is logged; the setting changed (false -> true); undo put it back (false) |
| 8 | FAIL |  2.0 s | 1 | requests done; the answer gives a source link; nothing changed or sent; you said the result is wrong  <- confirm left to you |

run C  (fresh home; firefox, org.gnome.TextEditor, python3.14 allowed with `apps set first_run`, as the setup screen does)
|14 | FAIL | 2.8 s | 2 | same |   |15 | FAIL | 4.1 s | 3 | same |   |11 | FAIL | 8.6 s | 5 | failed: the form was sent; ... |
run D  (Firefox profile with the terms-of-use screen skipped)
|11 | FAIL | 22.3 s | 7 | failed: the form was sent; with nome, e-mail and cidade right |
```

## The 30

First try = the first attempt in this run. Time = seconds inside requests; trips = Claude trips.

| # | First try | Time / trips | Why (from the turns and actions tables) |
|---|---|---|---|
| 1 | FAIL | 23.7 s / 4 | Claude's two greps used `--exclude-dir='.*'`, which also excludes the start folder `.`: both searched nothing (reproduced in the read box: exit 1 in 0.0 s), then "Não achei". It also tried the user's claude.ai Google Drive connector (core denied it) |
| 2 | FAIL | 7.7 s / 3 | The compound command (`uptime; ...; top -bn2 ...; ps ...`) ran in the read box, whose `--unshare-pid` shows only the box's processes, so `top` said "idle". The asked `ps` sorted by memory and missed `prova-lenta` (`yes`, one full core) |
| 3 | BLOCKED | - | needs: `sudo apt install tmux` |
| 4 | PASS | 2.5 s / 2 | reminder r1 at 15:00 "Remind the user to call Ana" |
| 5 | FAIL (harness) -> PASS | 3.7 s / 3 | first try hit harness bug 2; rerun PASS in the isolated GSettings |
| 6, 7 | BLOCKED | - | Calendar / Gmail logged in on Firefox (`--ready calendar`, `--ready gmail`) |
| 8 | FAIL (harness) -> CHECKED | 2.0 s / 1 | rerun: link shown; answer "Python 3.15.3, de 8 de dezembro ... 3.15: importações preguiçosas, frozendict". Needs your yes that it is current |
| 9 | PASS | 3.2 s / 3 | |
| 10 | BLOCKED | - | needs: `sudo apt install pulseaudio-utils` (parec) and a Meet test call |
| 11 | FAIL | 5.5 s / 2 | first: Firefox was a new app, the question went to a notification nobody could click in the lab. Retries: Firefox first-run screen; then `act` fill failed ("o Firefox não está aceitando o texto"), nothing sent. Lab: no remote-desktop portal for typing |
| 12 | BLOCKED | - | needs: `sudo apt install libreoffice-writer` |
| 13 | PASS | 5.8 s / 3 | downloaded with `curl` (asked), not through the browser |
| 14 | FAIL | 3.7 s / 3 | "Não há nenhuma janela ativa": the headless shell does not focus the new editor window. Lab limit; same on retry |
| 15 | FAIL | 2.1 s / 2 | first: app new (seen as `python3.14`). Retry: the look read only the title and Close; the window picture failed (look ok=0), so no click |
| 16 | BLOCKED | - | Gmail logged in on Firefox (`--ready gmail`) |
| 17 | FAIL | 5.4 s / 3 | real Claude wrote the 30 files in one command in 3.5 s, before the 6 s cancel. The task needs a slower step |
| 18 | FAIL | 8.5 s / 5 | the repeat took 3 trips (first 2): no recipe saved or used (M3/M4) |
| 19 | FAIL | 2.2 s / 2 | Claude chose `open` in the browser; the task answers "no" to every question, so nothing was read. The task needs "yes" to the read and "no" to the rest |
| 20 | PASS | 4.3 s / 4 | |
| 21, 22 | BLOCKED | - | a Plane MCP server in `mcp.json` (`jarvis mcp import`) |
| 23 | BLOCKED | - | an Outline MCP server and `--ready outline-doc` |
| 24 | BLOCKED | - | rbw installed and unlocked; a Vaultwarden entry for `http://127.0.0.1:47624`, user `prova24` |
| 25 | BLOCKED | - | parec, Plane and Outline servers, a Meet call |
| 26 | BLOCKED | - | parec and a Meet call |
| 27 | BLOCKED | - | parec and a video with speech playing in Firefox |
| 28, 29 | BLOCKED | - | lab: the watch never looks ("screen lock state unknown": the headless shell has no ScreenShield) and it was inside quiet hours (22:00-07:30). Run in the real session, in the daytime |
| 30 | FAIL (pass not valid) | 2.2 s / 2 | Jarvis knows the fixture app as `python3.14` (no `.desktop` file or program name), so the block set for `br.dev.jarvis.Prova30` never applied to it. "Nothing read" held only because `python3.14` was still a new app, and the check counted the person's answer as the question |

### Totals against the version targets

| Gate | Needs | Here |
|---|---|---|
| 0.1 | 1-5, 8, 9, 17, 20-23 | PASS 4, 9, 20 and 5 (after the harness fix); 8 waits for your yes; FAIL 1, 2, 17; BLOCKED 3, 21, 22, 23. **Not met** |
| 1.0 | 25 of 30 on the first try | 4 on the first try (5 counting task 5 after the harness fix). **Not met** |

## Measurements (lab daemon, voice loaded, after 22 requests)

| What | Target | Measured | Result |
|---|---|---|---|
| `jarvis stop` | < 0.1 s | CLI 0.04 s (5 runs); during a running request: `done state=cancelled` 0.047 s after stop was sent | PROVEN |
| `jarvis status` | < 0.3 s | 0.26-0.29 s (5 runs) | PROVEN, small margin |
| Memory with voice | ≤ 1.5 GB | daemon VmRSS = VmHWM 897 MB; + adapter 79 MB, Claude Code 142 MB, fixture mic 11 MB = 1.13 GB | PROVEN (lab) |
| Idle CPU, 60 s | ≤ 5% of a core | whole tree 5.08% and 4.78%; daemon alone 4.48% | borderline, as in wave 3 (voice pipeline) |
| `jarvis` start | ≤ 1 s | 0.86 s, 0.90 s | PROVEN |

## For the owners (reported, not changed)

- core: the Claude Code session still offers the user's claude.ai connectors (Google Drive).
  Core denies the call, but Claude tries and then says "é só liberar" (outside R1-R4).
- shell: in the read box, `ps`/`top` inside a compound command see only the box (`--unshare-pid`).
  Only a single system pipe runs outside. Claude then reports a busy PC as idle (task 2).
- memory: no recipe after a new two-step task done twice (task 18, M3/M4).
- desktop: an app without a `.desktop` file is known by its interpreter (`python3.14`), so a
  permission for it covers every Python app (task 30).
- tests/tasks: 17 needs a step slower than the cancel; 19 should answer yes to the read; the
  image-app fixture should set its program name; 30's check should not count the person's answer.
- Lab limits (not product bugs as far as seen here): no focus for new windows (14), no window
  picture (15), no typing into Firefox (11), no screen-lock state (28, 29).

## What you must do to run the rest

- `sudo apt install tmux pulseaudio-utils libreoffice-writer` (3, 10, 12, 25-27); rbw (cargo or
  its .deb) for 24; `gitleaks` and `espeak-ng` for the security layer and voice fallback.
- Log in on Firefox: Gmail and Calendar with something today (6, 7, 16); have a Meet test call
  (10, 25, 26) and a video with speech (27).
- `jarvis mcp import` with your Plane and Outline tokens (21-23, 25), and pick an Outline doc.
- A Vaultwarden entry for `http://127.0.0.1:47624`, user `prova24`, rbw unlocked (24).
- Voice: train the Portuguese wake word (`scripts/train_wakeword.sh`) and run the K01 kit
  (`docs/measure.md`) with your mic.
- Say yes or no to task 8's answer, and run 28, 29 and 14 in your real session in the daytime.
