# Wave 2 evidence: voice (K15, K16, K17, K18, K29)

Owner paths: `src/linux_jarvis/audio/` (not `capture/`, not `api.py`), `tests/unit/voice/`,
`tests/audio/{make_fixtures,prove_voice,test_voice_fixtures}.py`, `scripts/train_wakeword.*`,
this file and `docs/dev/requests/voice.md`.

Rules kept in this wave: the real microphone was never opened, nothing played on the
speakers, the echo-cancel module was never loaded, the shortcuts were never installed and
gsettings was never written. Every test uses audio files. Real Claude calls: 0.

Machine facts: `parec`, `pactl`, `playerctl` and `espeak-ng` are **not installed**;
`wpctl`, `loginctl`, `pw-record` and `gsettings` are. Models come from
`~/.cache/jarvis-research-da/models/` and are checked by sha256 (`audio/models.py`).

## Status per requirement

| Code | Done when (plan) | Result | Evidence |
|---|---|---|---|
| V1 | Answers 19 of 20 calls with music in the background; at most one false alarm a day | CHECKED (fixtures); NOT DONE (19/20 on a real mic, Portuguese model) | Fixture "Hey Jarvis": scores 0.503 (Ryan), 0.575 (Guy), 0.907 (Guy + command); long Portuguese speech 0.017, noise 0.003. Confirm band 0.5-0.95 needs the name in the transcription (`test_unsure_score_needs_the_name_in_the_transcription`, fixture `test_wake_word_on_hey_jarvis_needs_and_gets_the_transcription`). The Portuguese model `jarvis_pt.onnx` is not trained: the kit is in `scripts/train_wakeword.{md,sh}`; until then "Jarvis" said the Portuguese way is found by transcription (shortcut in `pipeline.py`) or by the 10-recording templates (plan B, `wake.TemplateDetector`) |
| V2 | Understands and answers in the language spoken | **PROVEN** (understanding, fixtures); CHECKED (answer language) | Parakeet on fixtures: "Hey Jarvis! Abaixe o volume." (0.39 s), long Portuguese sentence exact (0.46 s), "Para tudo." (0.12 s). Short phrases retried with the "Teste de voz." prefix: "Pausa" → "Teste de voz. Pausa.". `language_of` picks pt/en; brain gets "The user spoke Portuguese." in `extra_context` (no language parameter yet, see requests) |
| V3 | Starts speaking within 2 s after the end of speech | **PROVEN** for each part, not end to end | End of speech found 0.3-0.6 s after the voice stops (`test_end_of_speech_comes_0_4_s_after_a_command`); STT 0.12-0.46 s with the 0.15 s early start; real edge-tts first audio 0.70-0.86 s (three runs today, `JARVIS_TEST_NETWORK=1`), 0.69-1.46 s in earlier probes with some timeouts. Claude's time is not in this wave. A beep plays if the first sentence takes over 1.2 s (`test_beep_when_the_first_sentence_is_late`) |
| V4 | Listens 8 s more after answering | CHECKED | `test_follow_up_window_is_8_seconds` (window opens when the speech ends) |
| V5 | Talking over pauses voice and task within 0.5 s, with or without headphones; "para" cancels | CHECKED on an idealized echo mix (voice pause); CHECKED (task pause, headphones); NOT DONE on real hardware | `test_talking_over_jarvis_pauses_within_0_5_s_and_para_tudo_cancels`: pause 272-309 ms after the user's voice starts; the player stops within 0.03 s (`last_stop_seconds`). "Para" → cancel, "Para tudo." → cancel, "Abre o terminal, por favor." → next request, noise → resume after 1 s. The echo-cancelled channel in that test is an **idealized** filter (echo 26 dB down), not the real module. Speech now plays into `jarvis_aec_sink` when the module is loaded (`Player.route_to`; sink lookup checked read-only on this machine). Without the module, barge-in listens on the raw mic only with a calibrated gate, so Jarvis never pauses himself (`test_without_echo_cancelling_jarvis_never_pauses_himself`, fixtures). The task pause is the `VoicePaused` event: core must honour it (requests) |
| V6 | Volume, pause, lock and stop within 1 s, without Claude | CHECKED (right `run` call within 1 s, fake run); NOT DONE (execution through the real policy and shell) | Fixture "Hey Jarvis, abaixa o volume" → `run wpctl set-volume @DEFAULT_AUDIO_SINK@ 10%-` within 1 s of the end of speech, real time (`test_hey_jarvis_abaixa_o_volume_runs_wpctl_without_claude`, `test_command_runs_within_1_s_of_the_end_of_speech`). Real daemon log: `heard 1.5 s (pt) -> command:volume_down`, then the run tool refused by the stub policy (deny by default) and voice showed the reason. Commands go only through `tools.call("run")` under `Origin.VOICE` (`test_direct_command_runs_through_the_run_tool`). Not observed: policy and shell allowing `wpctl`/`playerctl`/`loginctl` from voice without a question (requests to shell #11); `playerctl` is not installed |
| V7 | Links, code and lists go to a notification and are not spoken | CHECKED | `test_say_without_voice_goes_to_a_notification_and_show_is_never_spoken`, `test_split_show_keeps_shown_parts_out_of_speech` |
| V8 | mute closes the microphone; in quiet hours, answers only in writing | CHECKED (mute closes the capture process; quiet hours); NOT DONE (GNOME's mic indicator going away, needs parec on a real session) | Real daemon with the fixture mic (`JARVIS_MIC_FILE`: the capture process is a Python WAV reader, not parec): `jarvis mute` → "Microphone closed.", 0 capture processes; `jarvis talk` while muted → "What happened: The microphone is muted. / How to fix: Open it with: jarvis mute off", exit 1; `jarvis mute off` → 1 process. Quiet hours: `test_quiet_hours_answer_in_writing`, `test_time_is_answered_locally_and_in_writing_in_quiet_hours` |
| V9 | Local voice takes over within 1.5 s | **PROVEN** (1.40-1.42 s, NULL output) | edge-tts stream blocked (real edge-tts code, network call patched to never answer): the local Piper voice's **first audio frame** reaches the device 1.403, 1.418, 1.417, 1.418 s after the request (`test_local_voice_takes_over_within_1_5_s_when_edge_is_blocked`, measured at `Player.first_frame_at`, not at the speaking flag). Edge-tts now gets 1.4 s (`EDGE_DEADLINE`) so the last 0.1 s is for the device; before this fix the flag came at 1.52 s and the target was missed. Real daemon log: "edge-tts gave no audio in 1.5 s (TimeoutError); local voice takes over". Output is miniaudio's NULL backend, so the real sound server's start-up time is not in the number |
| K15 | Microphone, VAD, ring buffer | CHECKED; NOT DONE (real mic) | parec command and source choice (`test_capture_command_is_parec_16k_mono_and_falls_back_to_pw_record`, `test_choose_source_never_bluetooth_outside_a_call`); 16 kHz, 512-sample blocks (32 ms), 2 s ring buffer; VAD pause 0.4 s short / 0.8 s long |
| K17 | Echo calibration (1 min) | CHECKED (code only) | `test_calibration_measures_echo_and_lowers_the_confirm_threshold` with a fake recorder |
| K18 | Shortcuts install/restore | CHECKED (code only, never applied) | `test_hotkeys_install_and_restore_with_a_fake_gsettings`: restore reads the list again and removes only Jarvis's two entries, so a shortcut the user added after installing stays; doctor shows "✗ shortcuts" with the fix |
| — | Ducking other apps, not during calls | CHECKED | `test_ducking_lowers_other_apps_and_restores_exactly` (fake pulse) |
| — | Names from memory fix the transcription | CHECKED | `test_names_from_memory_fix_the_request` ("abre o plano" → "abre o Plane"); real daemon calls `memory.recall` every 10 min |
| — | Offers from watch answered by voice ("pode", "agora não", "não sugere isso"), "olha a cada 5 minutos" | CHECKED | `test_offer_answers_only_while_an_offer_is_open`, `test_open_offer_is_answered_by_voice`, `test_watch_interval_by_voice`; outside watch's 10 s-60 min the phrase changes nothing and Jarvis says the limits (`test_watch_interval_outside_the_limits_changes_nothing`) |
| — | "Modo cauteloso" by voice: tightens at once, looser opens the confirmation | CHECKED | Voice calls policy's `change_mode` (the `jarvis mode` path) and shows its message; with the stub policy it says "Changing the mode by voice is not available yet. Run: jarvis mode careful" (`test_mode_by_voice_goes_through_policy_or_says_it_is_not_there`). Not run against the real policy engine |
| — | `voice.keep_model_loaded = false` frees the model | CHECKED | Parakeet is freed after 5 idle minutes and loads again on the next phrase (`test_model_is_freed_only_after_idle`; shortcut, the plan gives no number) |
| — | Model files checked by sha256 | CHECKED | Every downloaded model in `models.FILES`; `jarvis_pt.onnx` loads only when it matches `PT_WAKE_SHA256`, pinned in the commit that adds it (`test_portuguese_wake_model_loads_only_with_the_pinned_hash`). Plan-B templates are the user's own WAV recordings, read with `wave`, not code: no hash |
| — | Words of talk not meant for Jarvis are not kept | CHECKED | `Heard.text` is empty for route "ignored" and never in the event's repr (`test_ignored_talk_keeps_no_words`) |
| — | Requests made while the screen is locked wait for the unlock | CHECKED | `test_request_made_while_locked_waits_for_the_unlock` ("para" drops it) |
| — | Speech-to-text for capture chunks (`stt` backend) | CHECKED; registered only when the slot exists | `test_chunk_transcriber_refuses_until_the_model_is_loaded` |
| — | RAM with the models loaded, target ≤ 1.5 GB | **PROVEN** | `prove_voice.py`: Parakeet 665 MB, + 2 VAD + wake 703 MB, + Piper 736 MB, peak 1044 MB while decoding 20 s (3.80 s). Real daemon VmHWM 983 MB |
| — | Errors say what happened and how to fix | **PROVEN** | `jarvis doctor` below; `test_missing_models_are_reported_with_a_fix` |

## Real daemon run (isolated)

`JARVIS_HOME=/tmp/voice-home JARVIS_SUBSYSTEMS=voice JARVIS_MIC_FILE=/tmp/voice-home/demo.wav
JARVIS_AUDIO_OUT=null` with `PULSE_SERVER` and `DBUS_SESSION_BUS_ADDRESS` pointed at missing
sockets, so the user's sound server and session were never reached. `demo.wav` is fixture
audio: "Hey Jarvis, abaixa o volume", then a Portuguese request.

```
$ jarvis                      → ● On.
$ jarvis status               → Microphone  loading the voice models
                              → Microphone  open, waiting for “Jarvis”   (models in 4.0-5.2 s)
log: heard 1.5 s (pt) -> command:volume_down     (run refused by the stub policy, reason shown)
log: heard 2.0 s (pt) -> request                 (brain not built → spoken error)
log: edge-tts gave no audio in 1.6 s (TimeoutError); local voice takes over
$ jarvis talk                 → Listening for your request.   (row: listening to you)
$ jarvis mute                 → Microphone closed.             (0 mic processes)
$ jarvis talk                 → What happened: The microphone is muted.
                                How to fix: Open it with: jarvis mute off      (exit 1)
$ jarvis mute off             → Microphone open.               (1 mic process)
$ jarvis doctor               → ✓ voice models  ✗ echo cancel (fixable, not applied)  ✓ local voice
                                ✗ Portuguese wake model  ✗ playerctl  ✗ shortcuts
idle CPU: 45 ticks in 10 s (about 4.5 % of one core)
$ jarvis quit                 → Jarvis is off.
```

The last rerun (after the offer, lock and fallback changes) gave the same log lines.

## Tests and checks

```
uv run pytest tests/unit/voice tests/audio/test_voice_fixtures.py tests/test_import_boundaries.py \
  tests/contract tests/unit/test_daemon.py -q      → 162 passed, 1 skipped (network)
JARVIS_TEST_NETWORK=1 uv run pytest tests/audio/test_voice_fixtures.py -k "edge or local_voice_takes" -s
                                                    → 2 passed ×3 (edge 0.70-0.86 s, local 1.52 s)
uv run ruff check / ruff format --check (voice files) → clean
uv run pyright (voice files)                          → 0 errors, 0 warnings
```

Fixtures: `uv run python tests/audio/make_fixtures.py` writes them to
`~/.cache/linux-jarvis/test-audio` (edge-tts and Piper voices, synthetic echo mixes).
The fixture tests skip when the models or fixtures are missing.

## Fixes found while proving

- ONNX Runtime spin threads took the daemon to 910 % CPU; the wake model now runs with one
  thread and no spinning (idle 4.5 % of one core).
- miniaudio's `buffersize_msec` is the callback period; stopping took 42-54 ms. Now 3 × 20 ms
  periods and a non-blocking halt: under 0.03 s.
- A Ryan timeout dropped the English voice for good; now only 3 real failures switch to Oliver.
- "Jarvis" alone transcribes as "Já vi"; short unnamed phrases are joined with the next one.

## Fix pass (review findings)

| Finding | Result |
|---|---|
| Without the echo-cancel module, Jarvis's own voice paused and cancelled him | Fixed. Barge-in on the raw mic needs a gate calibrated on the raw echo; without calibration it is off. The reviewer's probe (`/tmp/voice-review/probe_selfbarge.py`, echo 0.1 and 0.5, `aec=None`) printed `VoicePaused` + `barge:cancel` before; now it prints nothing. Fixture and unit tests added |
| Speech did not play into `jarvis_aec_sink` | Fixed in code: `Player.route_to(AEC_SINK)` when the AEC source exists (pulse device id = sink name, checked read-only: an existing sink resolves, `jarvis_aec_sink` → None today). V5 relabelled CHECKED (idealized mix) |
| `hotkeys.restore` dropped shortcuts added after install | Fixed: reads the current list, removes only `jarvis-*`. Signature is now `restore(run=gsettings)` |
| V6 labelled PROVEN | Relabelled: CHECKED with fake run; real execution NOT DONE |
| "olha a cada 1 segundo" got around watch's limits | Fixed in voice (10-3600 s, else a spoken answer with the limits); request to watch to validate the event too |
| V9 labelled PROVEN at 1.52 s | Fixed: edge-tts gets 1.4 s; first audio frame at 1.40-1.42 s |
| Beep and sentence could play at once | Fixed: `Player.play` plays one clip at a time; a halt while waiting applies to the waiting clip (`test_player_plays_one_clip_at_a_time_and_a_halt_while_waiting_applies`) |
| Stale early decodes queued | Fixed: `Speculator.start/drop` cancel a decode that has not started (`test_speculator_cancels_stale_decodes_that_have_not_started`) |
| Mode phrases were silent no-ops | Fixed: policy's `change_mode`, or a notification saying it is not there yet |
| PT wake model loaded without a hash | Fixed (pinned hash required). Templates: not a model, see table |
| `keep_model_loaded` ignored | Fixed (release after 5 idle minutes) |
| V8 labelled PROVEN | Relabelled CHECKED; indicator needs parec on a real session |
| Ignored talk on the bus with its words | Fixed (empty text, `repr=False`) |

Commands of the fix pass:

```
uv run pytest tests/unit/voice tests/audio/test_voice_fixtures.py tests/test_import_boundaries.py \
  tests/contract tests/unit/test_daemon.py -q      → 174 passed, 1 skipped (network)
JARVIS_TEST_NETWORK=1 uv run pytest tests/audio/test_voice_fixtures.py -s -k "real_edge or local_voice_takes"  (×3)
                                                    → edge first audio 0.772 / 0.765 / 0.851 s;
                                                      local voice first frame 1.418 / 1.417 / 1.418 s
barge-in on fixtures (idealized AEC): pause 272 / 276 / 309 ms after the voice, player stop 14.5 / 0.2 / 18.2 ms
uv run python /tmp/voice-review/probe_selfbarge.py 0.1 (and 0.5)   → no events (before: VoicePaused, barge:cancel)
isolated daemon (same env as below): models in 4.0 s; heard 1.5 s -> command:volume_down;
  heard 2.0 s -> request; mute → 0 capture processes, mute off → 1; quit
ruff check / ruff format --check / pyright (voice paths) → clean, 0 errors
```

## Not done in this wave

- Portuguese wake model (needs the training run; kit shipped).
- Echo-cancel module loaded and checked on real hardware; real mic and speaker never used.
- The question channel (`AskChannel`) for voice: needs a hook from core.
- End-to-end V3 (needs core and Claude).

## Wave 3 follow-ups

| Item | Status | Evidence |
|---|---|---|
| core.md 13 + voice.md 2: `brain.submit(text, origin=Origin.VOICE, language=...)`, no "The user spoke ..." | PROVEN (in-process daemon, real core + fake ACP adapter) | E1 below: `turns.origin = voice`, the prompt holds `language: pt` and not "The user spoke"; `test_voice_request_goes_to_claude_with_origin_and_language` |
| voice.md 9: mode by voice through `isinstance(ctx.policy, PolicyControls)` | CHECKED | `test_mode_by_voice_goes_through_policy_or_says_it_is_not_there` (stub: "run jarvis mode"; an engine with the three `PolicyControls` methods: `change_mode(Mode.CAREFUL)`) |
| core.md 9 / voice.md 7 / capture.md 3 / shell.md notify: voice and notification ask channels, installed with `ctx.set_ask_channel(VOICE/SCHEDULE/OFFER)` | PROVEN (a voice request's question answered by a click: real core and policy, private bus) / PROVEN (Notify reaches the real GNOME Shell 50.1, headless, closed on timeout) / CHECKED (a heard "sim"/"não" becoming the answer: fake audio, and `answer_question` called directly in E1) | E1, E2 below; `tests/unit/voice/test_ask.py` (7, private `dbus-daemon`), `test_open_question_is_answered_by_voice_while_working`, `test_yes_said_over_an_open_question_answers_it`, `test_question_answers_only_while_a_question_is_open` |
| voice.md 3: `stt` registered without `try/except KeyError`; `ChunkTranscriber(audio.api.Transcriber)` | CHECKED | `test_stt_slot_and_ask_channels_are_installed` (also: VOICE → `VoiceAsk`, SCHEDULE/OFFER → `NotificationAsk`, CLI → none from voice) |

What the channels do (plan 553-554, 1104): a voice request's question is spoken (not in quiet
hours, not without a loaded voice) and shown as a notification with one button per option; a
click or a spoken "sim"/"pode"/"claro"/"não"/"agora não" answers (only while a question is open,
and they win over an open offer's "pode"); said over Jarvis it answers too and stops the rest of
the question. The countdown's options ("cancel", "go"): "sim" = go, "não" = cancel. "Cancela"
still stops the whole task. Schedule and offer requests: the notification only. No answer in
`question.timeout`, a dismissed notification or no notification server = `NO_ANSWER`; the
notification is always closed afterwards (no stale buttons).

E1: voice → core (fake ACP adapter) → real policy engine (careful mode) → `ctx.ask_channel` →
`VoiceAsk` → notification on a private bus (`dbus-run-session`, fake server from
`tests/unit/voice/test_ask.py`) → answer. Script `/tmp/voice-w3/e2e.py`, `JARVIS_HOME` a temp
folder, three runs:

```
JARVIS_HOME=$H LANG=pt_BR.UTF-8 env -u DISPLAY -u WAYLAND_DISPLAY dbus-run-session -- \
  .venv/bin/python /tmp/voice-w3/e2e.py click|spoken|spoken-no
notification: {"summary": "Posso? run touch notes.txt", "body": "Ação: run touch notes.txt\nCommand: touch notes.txt\nFolder: ~",
               "actions": ["yes", "Sim", "no", "Não"], "urgency": 1, "t": 60000}
question open in voice: True
click     → shell backend calls: [('shell.run', 'touch notes.txt')]  closed: [1]
spoken    → shell backend calls: [('shell.run', 'touch notes.txt')]  closed: [1]
spoken-no → shell backend calls: []                                  closed: [1]
context has 'language: pt': True | 'The user spoke': False
actions table: ('run', 'asked', 'user', ...) ×2 and ('run', 'refused', 'user', ...); turns.origin: voice
```

"spoken" calls `VoiceSubsystem.answer_question("yes")`, which is what `DaemonHost.answer` runs on
the core loop when the pipeline hears "sim"; the pipeline step itself is CHECKED with fake audio.
(A desktop-notifier `AttributeError` in that log comes from another notification path calling
`GetServerInformation`, which the fake server does not implement.)

E2: the notification channel against the real GNOME Shell notification server, inside the
isolated headless recipe (`libraries-desktop-audio.md` section 15: private session bus, empty
system bus, temp XDG dirs). Script `/tmp/voice-w3/probe.py`:

```
server: ['gnome-shell', 'GNOME', '50.1', '1.2'] capabilities: ['actions', 'body', 'body-markup', 'icon-static', 'persistence', 'sound']
answer: Answer(value='no', timed_out=True) after 1.51 s
seen: ('NotificationClosed', [1, 3])     # 3 = closed by our CloseNotification after the timeout
```

A click on GNOME Shell's button was not tried (no input path in the headless shell); the click
path is CHECKED on the fake server (E1, `test_a_click_answers_and_the_buttons_carry_the_real_fields`).

Checks:

```
uv run pytest tests/unit/voice tests/test_import_boundaries.py tests/contract tests/unit/test_daemon.py tests/audio -q
                                                    → 189 passed, 1 skipped (network)
uv run ruff check / ruff format --check / pyright on audio/{ask,service,pipeline,commands,bargein,__init__}.py,
  tests/unit/voice, scripts                         → All checks passed, 0 errors
```

Not done: the spoken question and a spoken "sim" on the real microphone and speakers (never used
here); a click on a real GNOME notification button.

## Fix pass after the wave 3 review (audio)

| Finding | Status | Evidence |
|---|---|---|
| P5 by voice for apps and sites, "modo autônomo", timed modes (plan 245, 330, 378, 385) | CHECKED (real policy engine and real apps.toml; the notification click is a fake) | Run below. Phrases: "bloqueia/libera o X", "o X só quando eu pedir", "nunca olhe este site" (the active tab's host from `ActiveWindowChanged`), "bloqueia este app", "modo autônomo", "modo X por uma hora / 30 minutos / meia hora". Names are matched by sound against the apps.toml keys (app and site tied at the best score both change); a name that matches nothing goes to Claude as a normal request. Tests: `test_modes_by_voice_with_and_without_a_deadline`, `test_app_and_site_permissions_by_voice`, `test_resolve_app_against_apps_toml_keys`, `test_app_and_site_permissions_by_voice_go_through_policy`. Not run with spoken audio |
| Mic comes back on its own (plan 2654); a plugged mic is used | CHECKED; BLOCKED on the real sound server (needs `sudo apt install pulseaudio-utils` for parec, and a source plug that this shared desktop must not get) | `mic.watch_sources` subscribes read-only to pulse `source` new/remove and `server` change, and fires again on every reconnect (sound-server restart). Voice reopens only when the chosen mic changed or is closed, then posts `MicrophoneChanged`. A capture that ends on its own (`ParecStream.on_end`) is retried after 1, 2, 5, 10, 30, 60 s. Tests: `test_microphone_reopens_when_a_source_appears_or_the_capture_ends`, `test_watch_sources_reports_new_and_removed_sources`, `test_parec_stream_reports_an_end_it_did_not_ask_for` |
| Player stuck when the device stops calling back | CHECKED (fake device) | `Player._play` waits in 10 ms steps, returns at once on `halt()`, and gives up 2 s after the clip should have ended ("halted"). `test_player_gives_up_on_a_device_that_stops_calling_back`: the play returns, `halt()` frees a stuck play, the next beep is tried. Not reproduced on a real PipeWire restart |
| Ducked volumes lost on a crash; two quick wakes | CHECKED (fake pulse) | `Ducker` writes `$state/ducked.json` before lowering anything and `restore_leftovers()` runs at voice start; it touches only a stream of the same app still at the lowered volume. duck/restore hold one `asyncio.Lock`. Without the lock the race saved `{1: [0.3, 0.3]}`; with it `{1: [1.0, 1.0]}` (`test_two_quick_ducks_keep_the_real_volumes`, `test_volumes_left_ducked_by_a_killed_daemon_come_back`) |

Run (real `policy.engine.Engine`, isolated `JARVIS_HOME`, nothing clicked):

```
heard 'Jarvis, bloqueia o WhatsApp'            -> app_block name='whatsapp' value=None
   notified: Feito: whatsapp: bloqueado.
heard 'Jarvis, nunca olhe este site'           -> app_block name='@site' value=None
   notified: Feito: www.meubanco.com.br: bloqueado.
heard 'Jarvis, libera o Slack'                 -> app_allow name='slack' value=None
   notified: Clique em Permitir na notificação para aplicar: slack: liberado. Nada muda até lá (60 s).
heard 'Jarvis, modo cauteloso por uma hora'    -> mode_careful name='' value=3600
   notified: Modo Cauteloso até 00:04, a partir da próxima ação.
heard 'Jarvis, modo autônomo'                  -> mode_auto name='' value=None
   notified: Clique em Permitir na notificação para passar para Autônomo. Nada muda até lá (60 s).
--- apps.toml after (no click given) ---
mode = "careful"
mode_until = 1798513496.8937032
mode_before = "balanced"
[apps]
whatsapp = "blocked"
slack = "blocked"
[sites]
"www.meubanco.com.br" = "blocked"
confirmations waiting for a click: ['Afrouxar o que slack permite?', 'Passar o Jarvis para o modo Autônomo?']
```

Checks: `uv run pytest -q tests/unit/voice tests/test_import_boundaries.py tests/contract` → 185 passed,
1 failed (`test_direct_command_runs_through_the_run_tool`: the shell fix in progress makes `run` call
the secret filter, and `tests/fakes.py` has no fake `secrets` backend, so it fails closed; not an
audio change). ruff check, ruff format --check, pyright → clean.
