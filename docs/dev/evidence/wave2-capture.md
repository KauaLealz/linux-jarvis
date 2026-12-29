# Wave 2 evidence: capture (K20, K21)

Owner paths: `src/linux_jarvis/audio/capture/`, `src/linux_jarvis/tools/listen.py`,
`tests/unit/capture/`. Commits: d85439f, b398e13, 296ae45 (+ this file and
`docs/dev/requests/capture.md`).

Machine facts: `parec` is **not installed** (`command -v parec` prints nothing), there is no
speech-to-text backend slot yet, and no real Claude call was made (0 of 0 allowed). So
recording and transcription are proven with fakes only.

## Status per requirement

| Code | What | Result | Evidence |
|---|---|---|---|
| O1 | Offer within 3 s when a call starts, not for blocked apps, nothing recorded before yes | **PROVEN** (offer, latency, not-a-call cases); CHECKED (blocked app, "no") | Run 1 and 2 below: offer notification 1.70 s after the call process started. Unit: `test_declined_offer_records_nothing`, `test_blocked_app_gets_no_offer` |
| O2 | Only that app's sound; in a call, also the user's mic | CHECKED; PROVEN for a failing parec (fix pass, Run 3) | `test_a_call_is_noticed_recorded_...` (one parec per app stream + one for the mic source), `test_parec_commands_are_the_plan_commands`, `test_a_parec_that_ends_at_once_...`, `test_when_every_recorder_dies_...`. In a browser call every stream of the process is recorded: Firefox warns when another tab plays (`test_a_browser_call_with_another_tab_playing_warns`); per-tab recording NOT DONE (measurement requested) |
| O3 | Stops within 5 s of the end, or at once on request; 2 min silence asks | CHECKED; PROVEN for `jarvis listen off` (nothing active) | `...ends_3_s_after_the_mic_is_released`, `test_a_video_stops_3_s_after_its_sound_ends`, `test_user_stop_is_immediate`, `test_two_minutes_of_silence_ask_once`. Real: CallEnded arrived in under 0.01 s after the process ended |
| O4 | Meet names from captions, most similar line within 3 s, no match = no name; mute respected | CHECKED | `test_caption_names_go_to_the_most_similar_line_within_3_s`, `test_short_or_ambiguous_lines_get_no_name` (a tie or a weak match is no name), `test_meet_lines_take_caption_names_or_none`, `test_mute_follows_the_meet_button`, `test_muted_at_start_never_records_the_user`, `test_meet_window_is_read_only_after_policy_allows_it`, `test_parse_meet_snapshot`. Snap app ids (`firefox_firefox`) PROVEN on this machine's snap cgroups (Run 4). Not run against a real Meet page |
| O5 | Summary, decisions, tasks with owners within 1 min | CHECKED | `test_call_offer_yes_records_then_summary_...`: `oneshot(kind="summary")` with the transcript, `Say(show=...)` with tasks and owners. Budget: 5 s tracks + at most 20 s drain, and Claude gets what is left of 60 s from the moment recording stopped (`test_the_summary_gets_what_is_left_of_the_minute`) |
| O6 | One yes saves minutes to Outline and tasks to Plane; offer reminders | **NOT DONE** (capture side CHECKED) | Capture asks one question for the list and sends one save request; reminders through `tools.call("schedule")`. But with the real policy each Outline/Plane write of the save turn asks again: the grant has `turn_id=None` and core does not carry the token (strict xfail `test_one_yes_covers_the_save_turn_with_the_real_policy`; requests/capture.md core 1, policy 2). Saved only when the action log shows the Outline write (`test_a_finished_save_turn_that_wrote_nothing_keeps_the_30_day_deletion`) |
| O7 | Questions during the meeting answered in writing | CHECKED (capture side) | `listen read` returns up to 400 lines (long text to a file). Answering inside `<show>` is core's prompt; context line requested from core |
| K20 | `jarvis listen` / `listen off`, listen tool (start sensitive, read/stop free) | **PROVEN** for the command wiring and error paths; CHECKED for streaming lines, stopping an active capture and the tool's start/read/stop split | Run 2: `jarvis listen off` → "Não estou ouvindo nada."; `jarvis listen` with a playing app → policy question as a notification → "parec is not installed" + fix, exit 1. Unit: `test_listen_command_...`, `test_listen_tool_read_and_stop_are_free` |
| — | Retention: unsaved transcripts 30 days, audio deleted at the end | CHECKED | `test_unsaved_transcripts_go_after_30_days`, `test_audio_is_deleted_unless_kept` (`privacy.keep_audio`), `test_a_finished_save_turn_that_wrote_nothing_keeps_the_30_day_deletion` |
| — | Chrome warning before starting | CHECKED | `test_chrome_is_warned_before_starting` (question field "Note") |
| — | Errors say what + how to fix | **PROVEN** | `jarvis doctor` and `jarvis listen` output below; unit `test_errors_say_what_and_how_to_fix`, `test_parec_missing` |
| — | Secret filter before storing (fails closed) | CHECKED | `test_secret_filter_fails_closed` |
| — | Status row "listening", doctor checks | **PROVEN** | `jarvis status` → "Ouvindo – desligada"; `jarvis doctor` → parec ✗ with fix, sound server ✓ |

## How the real runs were isolated

The user's sound server and session were never touched. `/tmp/capture-proof/run.sh` starts
a private `pipewire` + `pipewire-pulse` under `XDG_RUNTIME_DIR=/tmp/capture-proof/home/run`
(no session manager, so no real device is opened), a private session bus
(`dbus-run-session`) and an empty stand-in system bus (as in libraries-desktop-audio.md
section 15). Every script asserts `PULSE_SERVER` points inside `/tmp/capture-proof` and the
session bus is not `/run/user/1000/bus`. The isolated server reported
"PulseAudio (on PipeWire 1.6.2) 15.0.0" with only `auto_null`. A virtual mic was made there
with `module-null-sink media.class=Audio/Source/Virtual sink_name=proof_mic`. The fake
"call" is one `gst-launch-1.0` process playing a test tone into `auto_null` and recording
`proof_mic`. A fake `org.freedesktop.Notifications` on the private bus logs each question
and clicks the first button.

## Run 1: real pulse event stream → engine (`proof_call.py`)

```
$ /tmp/capture-proof/run.sh .venv/bin/python /tmp/capture-proof/proof_call.py
watcher connected: True | streams at start: []
1. call process pid=1454850: CallStarted after 1.76 s -> [CallStarted(app='gst-launch-1.0', pid=1454850)]
   streams: [('play', 'gst-launch-1.0', 1454850, 'FakeMeet', None), ('rec', 'gst-launch-1.0', 1454850, 'FakeMeet', None)]
   resolve_app(None) = gst-launch-1.0 | in_call = True
   start -> parec_missing | O parec não está instalado, ... | Instale com: sudo apt install pulseaudio-utils
   process ended: CallEnded after 0.00 s -> [CallEnded(app='gst-launch-1.0', pid=1454850)]
2. play pid=1454949 + record pid=1454950 (different processes) for 3 s: new CallStarted = 0
3. both for ~0.6 s then gone: new CallStarted = 0
   streams left: []
```

The first attempt of this run found a real bug: for PulseAudio-protocol clients
`pipewire.sec.pid` is pipewire-pulse itself, so case 2 (two unrelated processes) was taken
for a call (`new CallStarted = 1`) and the pid shown was pipewire-pulse's. Fixed in b398e13
(see requests/capture.md, deviations).

## Run 2: the real daemon and CLI (`daemon_proof.sh`)

`JARVIS_HOME=/tmp/capture-home JARVIS_SUBSYSTEMS=policy,audio.capture`, inside run.sh.

```
$ jarvis
● Ligado. Modo Equilibrado, sem olhar.
$ jarvis status
  Ouvindo    – desligada
$ jarvis doctor
  ✗ parec (som dos apps)
      Sem ele, o Jarvis não consegue ouvir chamadas nem vídeos.
      Instale com: sudo apt install pulseaudio-utils
  ✓ Servidor de som
$ jarvis listen off
Não estou ouvindo nada.
--- a process opens the mic and plays sound (fake call)
call process started at 1798489817.956
--- notifications shown:
{"t": 1798489819.654, "summary": "Posso? listen to gst-launch-1.0", "body": "Ação: listen to gst-launch-1.0\nApp: gst-launch-1.0", "actions": ["yes","Sim","no","Não"], "timeout_ms": 60000}
{"t": 1798489819.957, "summary": "Gravar a sua voz também?", "body": "App: gst-launch-1.0\nPor quê: Não consigo ver o botão de mudo no gst-launch-1.0.", ...}
--- a video: one process only plays sound
$ jarvis listen
O que houve: O parec não está instalado, então o Jarvis não consegue gravar o som de um app.
Como consertar: Instale com: sudo apt install pulseaudio-utils
exit=1
--- notifications for jarvis listen:
{"t": 1798489826.409, "summary": "Posso? listen to gst-launch-1.0", ...}
$ jarvis quit
O Jarvis desligou.
daemon log: "call offer for gst-launch-1.0: O parec não está instalado, ..."
```

The offer came 1.70 s after the call process started (gst start-up + 1.2 s rule + one
0.25 s tick), under the 3 s target. The question went through the real policy subsystem
(sensitive → asks) and capture's notification channel. The daemon exited on `quit`.

## Fix pass (review findings)

| Finding | Result |
|---|---|
| A parec that fails is started again every tick; start says "listening" | Fixed: a recorder that ends while the session goes on is never started again for the same stream (`Session.dead`); an exit with no sound and no stop is an error; `start` fails when every recorder failed; when the app still plays but nothing records for 3 s the session ends with "Nothing of <app> is being recorded" |
| Snap apps get another id than desktop/policy | Fixed: `snap.<snap>.<app>-<uuid>.scope` / `.service` -> `<snap>_<app>`; also `jarvis-app-<id>-<hex>.scope`. One shared helper requested from desktop |
| A call records every tab of Firefox | Partly: warns once when the browser process plays more than one sound; per-tab recording needs a measurement (requested) |
| Saved to Outline+Plane whenever the turn is "done" | Fixed: saved only when policy's action log shows an MCP write to Outline that succeeded in that turn; otherwise "not saved" is said and the 30-day deletion stays |
| One yes does not hold with the real policy and core | Real; needs core + policy (requests written). O6 now NOT DONE, pinned by a strict xfail with the real policy engine |
| Meet reads skip policy and the site check | Fixed: each Meet window is checked once through `tools.runtime.authorized` as a `look` READ with its site; a refused window is never read |
| Names guessed on short or tied lines | Fixed: the line needs 3 matched words (all of a shorter line) and the best name must beat the next by 0.2, otherwise no name |
| Summary can take 85 s | Fixed: drain at most 20 s; Claude gets 60 s minus the time since recording stopped (at least 15 s) |
| K20 marked PROVEN beyond what ran | Fixed in the table above |
| Approval token in Claude's prompt | Fixed: removed; it waits for core's out-of-band `submit(approved=...)` |
| Muted at start still records the user | Fixed: `Engine.start(..., muted=, meet=)` creates the mic track already muted |

## Run 3: a parec that fails at once, real pulse events (`proof_dead.py`, fix pass)

Inside `run.sh` (isolated PipeWire, asserts `PULSE_SERVER` is under /tmp/capture-proof). A
stand-in `parec` on `PATH` prints "Stream error" and exits 1; the real `spawn()` starts it as
a subprocess. A `gst-launch-1.0` test tone plays into `auto_null`.

```
$ /tmp/capture-proof/run.sh .venv/bin/python /tmp/capture-proof/proof_dead.py
watcher connected: True | app playing: gst-launch-1.0
start raised: track_failed | A gravação do som do gst-launch-1.0 falhou: o parec terminou na hora (código 1). | Rode jarvis doctor e peça para ouvir de novo; se o app estava começando o som, espere um segundo antes.
parec starts in 3.1 s: 1 | --monitor-stream=37 --property=node.dont-reconnect=true --format=s16le --rate=16000 --channels=1 --client-name=jarvis --raw
sessions left: [] | ended: ['error']
captures row closed: True
```

Before the fix the reviewer's probe saw 8 starts in 2 s and `start` returning active.

## Run 4: snap app ids on this machine (read-only, fix pass)

```
pid 5633 (user-session-he): snap.snapd-desktop-integration.snapd-desktop-integration.service -> snapd-desktop-integration_snapd-desktop-integration
pid 343705 (dart:firmware-n): snap.firmware-updater.firmware-notifier.service -> firmware-updater_firmware-notifier
$ ls /var/lib/snapd/desktop/applications/   # desktop files are <snap>_<app>.desktop
code_code.desktop  firmware-updater_firmware-notifier ... obsidian_obsidian.desktop  postman_postman.desktop
```

No GUI snap with a `.scope` was running; that form is covered by `test_app_from_cgroup`.

## Checks

```
$ uv run pytest -q tests/unit/capture tests/test_import_boundaries.py tests/contract tests/unit/test_tools.py
107 passed, 1 xfailed   (fix pass; the xfail is the open O6 gap)
$ uv run ruff check / ruff format --check (capture paths, tools/listen.py, tests/unit/capture)
All checks passed! / 17 files already formatted
$ uv run pyright (same paths)
0 errors, 0 warnings, 0 informations
```

## Not done, and why

- Recording a real stream with `parec` (task: tone into a null sink): parec is not
  installed. Re-run `/tmp/capture-proof/daemon_proof.sh` style with a
  `--monitor-stream` once `pulseaudio-utils` is in, plus a session manager for links.
- Transcription in the daemon: no `stt` backend yet (requests/capture.md, voice).
- Meet captions against a real Meet page: needs the desktop captions read and a signed-in
  Meet; parser checked on a fixture snapshot only.
- Summary and saving with real Claude, Outline and Plane: 0 Claude calls allowed; fakes only.

## Shortcuts in the code

- `track.py`: energy threshold (-45 dBFS) instead of a voice detector.
- `meet.py`: captions parsed from `look` text; one full window read per second.
- `notify.py`: capture's own notification question channel.
- `service.on_listen`: `jarvis listen` asks by notification until the CLI stream answers asks.
- For a call, all streams of the calling process are recorded; Firefox warns when another
  tab plays sound (per-tab matching waits for a measurement).
- `store.saved_targets`: reads policy's action log rows of the save turn until core returns
  tool outcomes.
- Meet: the policy check is once per window, not per read.
- O6: the token is not carried into the save turn (core and policy requests).

## Wave 3 follow-ups

Items from `docs/dev/requests/capture.md`, capture's side.

| Item | Change | Result |
|---|---|---|
| foundation 1 | `audio.api.Transcriber` and `ctx.backends.stt` / `ctx.backends.brain`; the local protocol in `engine.py` is deleted | CHECKED (unit, pyright) |
| foundation 2 | `service.on_listen` asks through `ReplyAskChannel(reply)` | **PROVEN** that the question reaches the terminal (Run 5). The typed answer is lost by a foundation bug (requests/capture.md foundation 5), so it counts as no |
| policy 1 | `approve_list` through `isinstance(policy, PolicyControls)`; the stub policy falls back to one plain question | CHECKED (`test_end_of_meeting_list_goes_through_policy_list_approval`, `ListPolicy` now implements the protocol) |
| core 1 | `brain.submit(..., approved=token)`; the token is never in the prompt text | CHECKED against `core/api.py`. Core's `CoreBrain.submit` does not accept `approved` yet: until core lands it, the save turn raises `TypeError`. The strict xfail `test_one_yes_covers_the_save_turn_with_the_real_policy` still fails as expected (policy item 2 open), so it keeps its mark. **O6 stays NOT DONE** |
| core 3 | `service.saved_targets(result.outcomes)`: an MCP EDIT/SEND_CHANGE step with `ok` whose server is outline/plane; `store.saved_targets` (action-log parsing) removed | CHECKED (`test_call_offer_yes_...` saves "outline+plane"; `test_a_finished_save_turn_that_wrote_nothing_...` with a read and two failed writes keeps the 30-day deletion). Core does not fill `outcomes` yet: until then no transcript counts as saved |

Checks:

```
$ uv run pytest tests/unit/capture tests/test_import_boundaries.py tests/contract -q
XFAIL tests/unit/capture/test_service.py::test_one_yes_covers_the_save_turn_with_the_real_policy - O6 open: ...
67 passed, 1 xfailed in 3.89s
$ uv run ruff check src/linux_jarvis/audio/capture src/linux_jarvis/tools/listen.py tests/unit/capture
All checks passed!
$ uv run ruff format --check (same paths)
17 files already formatted
$ uv run pyright (same paths)
0 errors, 0 warnings, 0 informations
```

### Run 5: `jarvis listen` asks in its own terminal

`/tmp/capture-w3/run.sh`: private `pipewire` + `pipewire-pulse` under
`XDG_RUNTIME_DIR=/tmp/capture-w3/run` (no session manager, no device), private session bus
(`dbus-run-session`), empty stand-in system bus, `JARVIS_HOME=/tmp/capture-w3/home`,
`JARVIS_SUBSYSTEMS=policy,audio.capture`. A `gst-launch-1.0` test tone plays into
`auto_null`; `jarvis listen` runs in a pseudo-terminal (`script -qec`) and "y" is typed
4 s later. The user's sound server stayed up (`systemctl --user is-active pipewire
pipewire-pulse` → active, active).

```
isolated: PULSE_SERVER=unix:/tmp/capture-w3/run/pulse/native session bus=unix:path=/tmp/dbus-10DEmgSJ2k
$ jarvis
● On. Mode Balanced, not watching.
$ jarvis listen   (in a pseudo-terminal; the user types "y")
? Allow this? listen to gst-launch-1.0
  Action: listen to gst-launch-1.0
  App: gst-launch-1.0
No answer in 60 s: counted as no.
What happened: the user said no
How to fix: Say yes when asked, or allow the app with: jarvis apps
exit=1
--- action log (policy), last listen row:
('listen', 'sensitive', 'refused', 'user', 'listen to gst-launch-1.0')
```

Before wave 3 this question went to a notification. It now prints in the terminal, but
the CLI answers "no" at once: `cli._read_tty_line` opens `/dev/tty` with mode `r+`, which
raises `io.UnsupportedOperation: File or stream is not seekable` on a terminal (Python
3.14.4); that is an `OSError`, so it returns None without waiting. Every CLI question has
this problem, not only listen. Reported as requests/capture.md foundation 5, with a fix
checked in a pseudo-terminal (two handles: `open("/dev/tty")` to read, `open("/dev/tty",
"w")` for the prompt).

Still missing on this machine: `parec` (`command -v parec` prints nothing). A "yes" would
stop at "parec is not installed" (Run 2), so recording stays BLOCKED (needs: sudo apt
install pulseaudio-utils).

Shortcuts closed: `service.on_listen` notification, `store.saved_targets` action-log
parsing, the `hasattr(policy, "approve_list")` check, and the token not sent to core.
