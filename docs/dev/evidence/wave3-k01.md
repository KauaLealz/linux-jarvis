# Wave 3 evidence: K01 measurement kit (version 0.0)

Date 2026-12-28. Owner paths: `scripts/measure/`, `tests/unit/measure/`, `docs/measure.md`.
States: **PROVEN** (seen in a real channel), **CHECKED** (tests or fakes only),
**BLOCKED** (cannot run here, with what it needs), **NOT DONE**.

Nothing here touched the user's desktop. No microphone was opened, no sound was played,
no window of the user's was read, and no gsettings, dconf, extension, sudo or apt was used.
The interactive parts (voice, echo, Gmail/Calendar/Meet, apps, weight) are for the user
to run (`docs/measure.md`). Real Claude prompts: 2 haiku prompts in the final proof, plus
6 haiku prompts while debugging a failure that did not happen again (see the last section).
Edge TTS: 3 sentences of text, nothing played.

## What was built

`uv run python -m scripts.measure` runs an interactive kit with 9 steps. Each step explains
itself and waits: Enter runs it, Esc skips it, q stops the kit and saves what was measured.
The kit prints one number per time-budget line (plan 1597-1621) with pass or fail and the
plan's fallback on a fail. It saves `<state>/measure-<date>.json` and `.md`, and a second
run on the same day merges its rows into the same files.

It reuses the modules' own code and reimplements none of it:
- the voice loop's `vad.SpeechDetector` and `vad.Endpointer`, `stt.Transcriber` and its
  prefix retry, `wake.WakeModels`/`verdict`/`has_name`, `bargein.BargeDetector`/`Gate`/`decide`,
  `commands.match`, `tts.EdgeVoice`/`LocalVoice`/`Player`, and `mic.Microphone`;
- `core.brain.AcpBrain` (one-shot session), `core.context.render`, and `core.stream.SpeechSplitter`;
- `memory.store.open_core` on a private copy of the user's memory;
- `tools.call("look")` over `desktop.backend.DesktopImpl`, with `AtspiBrowser` and
  `VaultSecretFilter`, under a read-only policy that refuses whatever `apps.toml` blocks.

Only numbers are saved. No window text and no audio are kept.

## Gate

```
$ uv run ruff check scripts/measure tests/unit/measure        -> All checks passed!
$ uv run ruff format --check scripts/measure tests/unit/measure -> 10 files already formatted
$ uv run pyright scripts/measure tests/unit/measure           -> 0 errors, 0 warnings, 0 informations
$ uv run pytest -q tests/unit/measure                         -> 24 passed in 8.85s
$ uv run pytest -q tests/unit/measure tests/test_import_boundaries.py tests/unit/test_tools.py -> 71 passed
```

The kit lives outside `src/`, so `test_import_boundaries.py` does not scan it. It wires the
desktop backend the way `daemon.py` and `tests/desktop` do, and every read still goes
through `tools.runtime.authorized`.

## Dry run (`JARVIS_HOME=/tmp/k01-home`)

```
$ JARVIS_HOME=/tmp/k01-home uv run python -m scripts.measure --dry-run
Dry run: nothing is recorded, sent, read or saved.
== 1. The name “Jarvis” in your voice  [wake]   ... ready: yes
== 2. Transcription, Portuguese and English  [stt] ... ready: yes
== 3. Talking over him: speakers and headset  [echo] ... ready: yes
== 4. Claude's first sentence  [claude]
20 short requests to each model (sonnet, haiku) ... This uses 40 requests of your plan.
   ready: no, needs claude-agent-acp (installer, or JARVIS_ACP_ADAPTER)
== 5..8 ... ready: yes
== 9. Weight with everything on  [weight]
   ready: no, needs jarvisd running (start it with `jarvis` before this step)
Time budget lines the kit fills (plan 1597-1621):
   Notice the end of speech        -  target <= 0.40 s (+1 block) NOT MEASURED
   ... (7 lines)
exit 0
$ ls /tmp/k01-home/state  -> No such file or directory   (nothing written)
```

`parec` is missing on this PC (`command -v parec` is empty). The kit then uses `pw-record`,
which is the fallback in `mic.capture_command`. The voice module marks that path
`shortcut:` because nobody has verified it on a live mic, so the user's run is its first
real test.

## Simulate (fixture audio, fake ACP adapter, fake desktop, local voice)

```
$ time JARVIS_HOME=/tmp/k01-home uv run python -m scripts.measure --simulate
   answered (score 0.50) / answered (0.57) / answered (0.90) / missed (0.02)   <- "Jarvis, abre..." (pt, no PT model yet)
   heard: Já vi. Abre o editor de texto e escreve uma lista de compras.
   heard: Abaixe o volume. -> volume_down    heard: Para tudo. -> stop    heard: Que horas são? -> time
   paused after 0.32 s; what you said understood: True        (speakers and headset fixtures)
   1/3: first sentence in 0.09 s ...                         (fake adapter, sonnet and haiku)
Time budget (plan 1597-1621):
   Notice the end of speech      0.66 s  target <= 0.40 s (+1 block) FAIL
        if it does not fit: A request longer than 1.5 s waits for a 0.8 s pause (plan 2099), ...
   Finish the transcription     0.000 s  target <= 0.15 s  PASS   (decoding took 0.17 s, max 0.49 s)
   Build the context            0.000 s  target <= 0.050 s PASS
   Send over ACP                0.001 s  target <= 0.030 s PASS
   Claude's first sentence      0.092 s  target <= 1.00 s  PASS
   Synthesize and play           0.59 s  target <= 0.35 s  FAIL   (local Piper voice in simulate)
   Total: end of speech to the first word  1.34 s  target <= 2.00 s  PASS
Saved: /tmp/k01-home/state/measure-2026-12-28-simulate.json / .md
real 16.5 s
```

Every row was filled. The other rows were: `stt_requests` 5.6% word error, `stt_commands`
4 of 4, `barge_self` 0, `wake_false` 0 in 0.4 min, the 8 window rows read through `look`
(240 elements, 0.05 s), and weight 990 MB with 0% processor (this is the kit's own
process, which has Parakeet loaded).

## Real measurement (safe part only)

```
$ JARVIS_HOME=/tmp/k01-real JARVIS_ACP_ADAPTER=/tmp/jarvis-research-claude/bin/claude-agent-acp \
    uv run python -m scripts.measure --yes --only claude,tts --models haiku --claude 2 --tts 3
   1/2: first sentence in 1.31 s
   2/2: first sentence in 2.13 s
Time budget (plan 1597-1621):
   Send over ACP                0.001 s  target <= 0.030 s PASS
   Claude's first sentence       1.72 s  target <= 1.00 s  FAIL
        if it does not fit: Haiku day to day, a smaller context and the confirmation sound (plan risks).
   Synthesize and play           0.94 s  target <= 0.35 s  FAIL
        if it does not fit: Local voice for the short sentences (plan K01).
Saved: /tmp/k01-real/state/measure-2026-12-28.json / .md
exit 0
rows: claude_haiku 1.719 s (1.31, 2.13); tts_first_audio 0.775 s (0.736, 0.814), 1 of 3 without
      audio (ConnectionClosedBeforeAudio)
```

Earlier real runs the same day gave a haiku first sentence of 0.77, 0.97 and 0.71 s, and
an Edge TTS first audio of 1.67 and 1.92 s (one of three failed). Both numbers move a lot
from run to run, which is why the user's run uses 20 of each.

## Requirements

| Item | State | Evidence |
|---|---|---|
| Interactive kit: every step explains itself, Enter runs it, Esc skips it | CHECKED | `test_esc_skips_a_step_and_q_stops_but_keeps_what_was_measured` (scripted keys). Real key reading in cbreak mode was not run here because there is no terminal for it |
| One number per budget line, with pass/fail and the fallback | PROVEN (simulate output and real output above) | `budget_lines`; `test_one_printed_line_per_budget_line_with_the_fallback_on_a_fail` |
| Results JSON and markdown in `<state>/measure-<date>.*`; a run the same day merges | PROVEN (files written under `JARVIS_HOME`) / CHECKED (merge) | `test_a_second_run_the_same_day_keeps_the_other_rows` |
| Dry run explains everything and writes nothing | PROVEN | output above; `test_dry_run_explains_every_step_and_writes_nothing` |
| Simulate with fixture audio and the fake brain | PROVEN | 16.5 s run above |
| Claude first sentence (sonnet, haiku, 20 each, configurable) | PROVEN for haiku with 2 prompts / CHECKED (sonnet, 20) | real run above; fake adapter: `test_claude_step_over_the_fake_acp_adapter` |
| Edge TTS on 20 sentences | PROVEN with 3 sentences | real run above |
| Wake word: 20 calls and 10 min of talk | CHECKED | fixtures (simulate) plus `test_a_call_is_answered_like_the_voice_loop` and `test_false_alarms_count_once_per_two_seconds`. Needs the user's mic and voice |
| Transcription: 20 requests and 10 commands, pt and en, word error | CHECKED | fixtures (`test_voice_steps_on_the_fixture_recordings`, marked audio) and `test_a_take_is_cut_by_the_voice_loop_and_timed_from_the_early_mark`. Needs the user's voice |
| Echo with and without a headset (barge-in) | CHECKED | fixtures; `test_barge_in_latency_and_what_was_said`, `test_without_echo_cancelling_the_speakers_case_does_not_listen`. Needs the user's speakers and headset |
| Gmail, Calendar and Meet read times, read-only | CHECKED | the fake desktop behind the real `look` tool (`test_window_reads_go_through_the_look_tool_and_keep_only_numbers`). An app blocked in apps.toml is refused, and the file is not changed (`test_an_app_blocked_in_apps_toml_is_not_read`). The real backend path is wired but was not run (it would read the user's windows) |
| Firefox Snap, VS Code, Slack and Flatpak readability | CHECKED | same as above |
| Weight: RAM and CPU for 1 h, configurable | CHECKED | `test_weight_samples_memory_and_processor` (the test's own process, 0.6 s). The real run samples jarvisd plus its children through `ping` and `/proc` |
| Context: memory search on a copy | CHECKED | `test_memory_is_searched_on_a_copy` (the user's database mtime does not change) |
| `jarvis setup --measure` | NOT DONE (on purpose) | The kit is `scripts/measure/` in the checkout and is not shipped in the package, so `cli.py` has nothing to call. No request was filed |

## Decisions and shortcuts

- **End of speech, budget line.** The value is the median over the requests, because those
  are the phrases that go to Claude. Requests longer than 1.5 s wait 0.8 s (plan 2099),
  while the budget allows 0.40 s. That gap is in the plan itself, and the kit shows it as a
  FAIL that names the cause. The commands' value is in the detail (0.43 s in simulate). The
  target allows one 32 ms block, because the end is only seen once per block.
- **Targets the plan does not give** are marked "assumed": 10% word error and 9 of 10
  commands.
- **Claude** is timed on a one-shot session that has no tools attached. Jarvis's
  conversation session also lists the 11 tools, which adds tokens to the input. Marked
  `shortcut:` in `steps.first_sentences`; evolve if the 0.1 numbers differ from these.
- **Barge-in, "understood".** The take keeps playing after the trigger, so the phrase is
  transcribed from the echo-cancelled source. The voice loop instead pauses and uses the
  raw mic. Marked `shortcut:` in `steps.analyze_barge`.
- **Echo gate.** The gate is `rms` of the source before the cue, as `calibrate.run` measures it.
  On the `barge_user_para_*` fixtures (a short "Para." with room noise), that gate never
  triggers. Simulate therefore uses the `barge_user_abre_terminal_*` fixtures. The voice
  team's own test sets the gate from the echo without the noise. Worth a look by voice: on
  a noisy room, calibration's gate may miss a short "para".
- **Synthesize and play** uses the start-up time measured in the echo step. When the echo
  step did not run, it uses the plan's 0.17 s.

## Not reproduced

The first real run gave "no answer came" for both haiku prompts. Every run after it
(four one-prompt debug runs and the final two) answered. The kit now records the stop reason of a prompt that
brings no text (`no text came (stop reasons: ...)`) so that a repeat can be diagnosed.
