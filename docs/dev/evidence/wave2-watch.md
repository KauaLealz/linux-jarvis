# Wave 2 evidence: watch (K22, K23)

Run on 2026-12-28, Ubuntu 26.04, GNOME 50 Wayland, Python 3.14.4. Labels: **PROVEN** (seen in
a real channel), **CHECKED** (unit test or fake only), **NOT DONE** (with the reason).

Nothing here touched the user's desktop: the proof daemon ran inside `dbus-run-session` (a
private session bus, with its own at-spi bus), `DISPLAY`, `WAYLAND_DISPLAY` and
`AT_SPI_BUS_ADDRESS` unset, `JARVIS_HOME=/tmp/watch-home`. Offers went to a fake
notification server on that private bus (`tests/unit/watch/fake_notify_server.py`), which
also pressed the buttons by emitting `ActionInvoked`, as GNOME Shell does. No real input,
microphone, speaker, gsettings or extension. Shell locale is pt_BR, so the daemon answered
in Portuguese.

## Gate

```
$ uv run ruff check src/linux_jarvis/watch tests/unit/watch     -> All checks passed!
$ uv run ruff format --check src/linux_jarvis/watch tests/unit/watch -> 16 files already formatted
$ uv run pyright src/linux_jarvis/watch tests/unit/watch        -> 0 errors, 0 warnings, 0 informations
$ uv run pytest -q tests/unit/watch tests/test_import_boundaries.py tests/contract -> 59 passed
(fix pass: 74 passed, see "Fix pass" below)
```

## Requirements

| Code | State | Evidence |
|---|---|---|
| K22 watcher, no Claude | PROVEN (notifications, downloads, terminals) / CHECKED (error dialogs) | daemon run below: triggers, notifications, downloads and terminals feed the look without a Claude call; screen text never reaches the log (`grep -c` of the screen strings in `daemon.jsonl`: 0) |
| A1 error -> offer in 10 s | CHECKED | S1: offer 0.62 s after a `ScreenError` posted by the rig. No module posts `ScreenError` yet (requests to desktop), so a real dialog is seen only by the next look; F4: that look now treats a new alert line with an error word as an error on screen (skips the 10-min limit) |
| A2 every minute, only if changed, 1 offer / 10 min | PROVEN | S4: only digits changed for 65 s, 2 reads, 0 Claude calls; F2: one character typed, 0 Claude calls; F3: an error notification of an allowed app ran a look at once but its offer waited (`offer: too soon`). S3 below predates the fix: a plain text line is no longer urgent, an alert line is |
| A3 Quero / Agora não / Não sugerir isso | PROVEN (buttons) / CHECKED (voice) | S2: "Quero" over D-Bus -> `brain.submit(origin=offer, accepted_offer=...)`; S6: "Não sugerir isso" -> reply `never`, next error in that app asked Claude but offered nothing (`kind refused`). Two "Agora não" and voice `OfferReplied(offer_id=0)`: unit tests |
| A4 not while typing, full screen, quiet hours; calls | PROVEN (typing via event) / CHECKED (rest; full screen has no emitter yet) | S5: typing for 6 s held an error offer; it appeared 8.7 s after the error (typing ended at about 5.5 s, plus 3 s). Full screen, lock, calls and quiet hours: unit tests. Atspi typing listener: headless GNOME, see below |
| A5 see when it looks, turn off | PROVEN | status row `a cada 30 s; o último foi há 5 s` (now only counts reads policy allowed; CHECKED); `jarvis watch off` -> 0 reads in 35 s, row `– desligado`; `LookChanged` event for the tray: CHECKED |
| L2 notify when the download ends | PROVEN (socket command) / CHECKED (refusal) | S8: `{"for": "download"}` then a `.part` renamed in the Downloads folder -> "Download concluído / relatorio.pdf está pronto." 0.07 s after the rename. Refused with what + fix when the folder is not watched: unit test. No utterance reaches `WatchFor` yet (core) |
| Quota >= 80 % / >= 95 % | PROVEN (fake meter) | S9: 85 % -> notice and row `a cada 5 min (cota do Claude em 85%)`; 96 % -> "Parei de olhar a tela ... Volto a olhar quando a cota renovar." |
| Never blocked/on-request apps, private windows, images, locked screen | PROVEN (blocked app events, fake policy) / CHECKED (rest) | F1: a `ScreenError` from Slack (blocked) ran no look and its text is in no summary; S7: a Slack notification stayed out. Unit tests: blocked app and private window, lock, unknown lock state blocks looks, a title part that reads another app's window drops the trigger text; the fake desktop asserts `image=False` |
| Notifications of allowed apps (session bus monitor) | PROVEN | S7 and `test_dbus_monitor.py` on a private `dbus-daemon`: `BecomeMonitor` sees `Notify`, own notifications ignored |
| Downloads watcher | PROVEN | `test_downloads.py` on a real temp folder (inotify): Firefox `.part` and Chrome `.crdownload` renames count, a plain copy does not |
| Watch prompt with real Haiku | PROVEN | 2 real calls, below |
| Voice "Jarvis, pode" | NOT DONE here | voice owner; watch accepts `OfferReplied(offer_id=0, reply="yes")` (requests/watch.md) |

## Daemon proof (rig + watch)

`tests/unit/watch/proof_daemon.py` runs the real daemon with a proof subsystem
(`tests/unit/watch/rig.py`) started before watch: it registers a fake desktop that reads
`$RIG/window.txt`, a policy that allows proactive reads of three apps, and a fake brain
that answers one sentence when the summary has an error word, else `<quiet/>`.

```
$ /tmp/watch-proof/start.sh   # dbus-run-session: fake notify server + proof daemon,
                              # JARVIS_SUBSYSTEMS=rig,watch, Downloads = /tmp/watch-home/dl
$ /tmp/watch-proof/scenario.sh
== S0 start
● Ligado há 7 s
  Olhar      a cada 1 min; o último foi há 7 s
brain calls: 1
{"oneshot": "look", "model": "quick", "at": 1798489997.31, "chars": 512, "reply": "<quiet/>"}

== S1 A1: error dialog -> offer
offer shown .624449213 s after the error event
{"id": 1, "at": 1798490005.35, "app": "Jarvis", "summary": "Jarvis", "body": "The build failed because a module is missing; want me to look?", "buttons": ["", "Quero", "Agora não", "Não sugerir isso"]}

== S2 A3: press Quero
{"submit": "The build failed because a module is missing; want me to look?", "origin": "offer", "accepted_offer": "The build failed because a module is missing; want me to look?", "at": 1798490005.46}

== S3 interval 30s; a new error line without an error event: the 10-min limit holds
$ jarvis watch 30s
Olhando a cada 30 s.
{"oneshot": "look", "model": "quick", "at": 1798490035.39, "chars": 161, "reply": "The build failed because a module is missing; want me to look?"}
"msg": "look asked Claude (161 characters, 66 new)"
"msg": "look skipped: offer: too soon"

== S4 only digits change for 65 s: reads but no Claude call
window reads: 2, Claude calls: 0
"msg": "look skipped: unchanged"
  Olhar      a cada 30 s; o último foi há 5 s

== S5 A4: typing for 6 s holds an error offer
offer shown 8.720013156 s after the error (typing ended about 5.5 s after it)
{"id": 2, "at": 1798490110.47, "app": "Jarvis", "summary": "Jarvis", "body": "The build failed because a module is missing; want me to look?", "buttons": ["", "Quero", "Agora não", "Não sugerir isso"]}
"msg": "look skipped: unchanged"
"msg": "look skipped: typing"
"msg": "look asked Claude (238 characters, 75 new)"

== S6 A3: Não sugerir isso blocks the kind for good
Claude calls: 1, new notifications: 0
"msg": "look asked Claude (336 characters, 72 new)"
"msg": "look skipped: offer: kind refused"
(1, 'error:org.gnome.TextEditor', 'yes', 'The build failed because a module is missing; want')
(2, 'error:org.gnome.TextEditor', 'never', 'The build failed because a module is missing; want')

== S7 notifications of an allowed app (firefox) and a blocked one (Slack) on the session bus
summary sent to Claude:
Time: Monday 17:35; user's language: pt
Notifications: 17:35 firefox: Upload failed: the server answered 500
Trigger: notification in firefox: Upload failed: the server answered 500
New text in window: org.gnome.TextEditor | notes.txt:
Already refused (do not suggest again): The build failed because a module is missing; want me to lo…
{"id": 5, "at": 1798490113.48, "app": "Jarvis", "summary": "Jarvis", "body": "The build failed because a module is missing; want me to look?", "buttons": ["", "Quero", "Agora não", "Não sugerir isso"]}

== S8 L2: tell me when the download finishes
{'message': 'Aviso quando o download terminar.', 'armed': 'download'}
notified .071861146 s after the rename
{"id": 6, "at": 1798490115.69, "app": "Jarvis", "summary": "Download concluído", "body": "relatorio.pdf está pronto.", "buttons": [""]}

== S9 quota
{"id": 7, "at": 1798490116.49, "app": "Jarvis", "summary": "Jarvis", "body": "A cota do Claude está em 85%, então só olho a tela a cada 5 min.", "buttons": [""]}
  Olhar      ! a cada 5 min (cota do Claude em 85%); o último foi há 4 s
{"id": 8, "at": 1798490118.49, "app": "Jarvis", "summary": "Jarvis", "body": "Parei de olhar a tela: a cota do Claude está em 96%. Volto a olhar quando a cota renovar.", "buttons": [""]}
  Olhar      ! pausado: cota do Claude em 96%; volta a olhar quando a cota      
  Olhar      a cada 30 s; o último foi há 9 s

== S10 A5: watch off stops at once
$ jarvis watch off
Parei de olhar. Para voltar: jarvis watch 1m
window reads in 35 s after off: 0
  Olhar      – desligado           
$ jarvis watch 2s
O que houve: '2s' não é um intervalo; use 30s, 1m, 5m ou off (de 10 s a 1 h).
Como consertar: Veja as opções com: jarvis watch --help
$ jarvis watch 1m
Olhando a cada 1 min.
interval = "1m"
  ✓ Notificações dos apps liberados
  ✓ Pasta de downloads
  ✓ Detecção de digitação
  ✗ Estado da tela bloqueada
      Sem isso, o Jarvis não pausa o olhar com a tela bloqueada.
$ jarvis status | tail -2
  Hoje: 0 pedidos, 3 sugestões, 0 recusadas
$ grep -c -E "ModuleNotFound|gardening|Upload failed" /tmp/watch-home/state/log/daemon.jsonl
0
```

The screen lock check fails there because the private bus has no `org.gnome.ScreenSaver`;
the lock watch itself is tested against a fake ScreenSaver on a private bus
(`test_screen_lock_state`).

## Real Claude (Haiku), 2 calls

The real `prompts/watch.md` text, through `claude -p --model haiku --system-prompt ...
--tools "" --strict-mcp-config --no-session-persistence --setting-sources ""` from an empty
folder (the core brain was not built yet; a first try with `--bare` failed at login and used
no quota).

```
== boring (the first look of the proof: a quiet document)
<quiet/>
== error (a traceback after a failed command in a terminal)
The user is running `uv run python app.py` and `requests` isn't installed in the project
environment. A likely fix is `uv add requests`, since uv manages the project's dependencies.
```

Two sentences on one line, in English because that summary was in English. Since then the
summary starts with `user's language: pt|en`. `parse_reply` keeps the first line, at most
280 characters.

## Typing listener in headless GNOME

The isolated recipe of docs/dev/libraries-desktop-audio.md (section 15, with the empty
private system bus), gnome-text-editor, text inserted with `Atspi.EditableText.insert_text`:

```
listener available: True
editor text view found: True text
focused: False editable: True
typing events seen while NOT focused: 0 | raw text-changed:insert events: 2
focused/active elements: []
```

The events reach the listener and the filter drops inserts into an element without focus.
The positive case (a FOCUSED element) is not proven: the headless shell has no seat, so no
element ever gets focus, and `Atspi.Component.grab_focus` failed (`atspi_error`).

## Not tested

- The `desktop-notifier` button callbacks against the real GNOME Shell (only against the fake
  server that emits the same `ActionInvoked` signal).
- `ScreenError`, `ActiveWindowChanged` and `FullscreenChanged` from the real desktop module (not
  built when this ran; watch only consumes them).
- The real policy engine for proactive reads (the fake allows three apps).

## Fix pass (review findings)

Same isolated setup (`/tmp/watch-proof/start.sh`, private session bus, rig + watch), then
`/tmp/watch-proof/fix.sh`. The rig now answers "unlocked" at start, as GNOME's ScreenSaver
does (the private bus has none, hence the doctor line). On the real session,
`gdbus call ... org.gnome.ScreenSaver.GetActive` answers `(false,)`, so looks run there.

```
== F0 start: lock state known (rig answers like GNOME), first look
  Olhar      a cada 1 min; o último foi há 5 s
Claude calls: 1
$ jarvis watch 10s
Olhando a cada 10 s.
== F1 ScreenError from a blocked app (Slack): no look
Claude calls: 0
0                                   <- summaries holding the Slack text
== F2 one character typed at the end of a line: below 30 new characters
baseline with the new line: Claude calls 1
after adding one '.': Claude calls 0
"msg": "look skipped: unchanged"
== F3/F4
F4 new alert line with an error word, no ScreenError event: offers 1
Trigger: error on screen: [90] alert "Build failed: ModuleNotFoundError: No module named requests"
notification trigger: Claude calls 1, new offers 0
"msg": "look skipped: offer: too soon"
== F5 doctor
  ✗ Estado da tela bloqueada
      Sem isso, o Jarvis não olha a tela (não sabe quando ela está bloqueada).
0                                   <- screen strings in daemon.jsonl
```

| Finding | Result |
|---|---|
| Offer text stored as a memory rule | fixed: memory gets "Proactive look: the user does not want help with errors/tips offered about <app>." (`test_refusal_note_is_written_by_watch_not_by_the_screen`) |
| ScreenError not gated; text of another window | fixed: gated by the app's permission (F1); a read whose app does not match drops the trigger text (unit). Window id requested from foundation |
| Every trigger skipped the 10-min limit | fixed: only an error on screen is urgent (F3, `test_other_triggers_wait_for_the_offer_limit`) |
| One edited character counted the whole line | fixed: line diff, then character diff (F2, `test_one_edited_character_counts_one_and_moved_lines_none`) |
| A1/dialogs/full screen labeled PROVEN without an emitter | relabeled CHECKED; a new alert line with an error word in the window just read is now an error on screen (F4) |
| Terminal failures ignored all day | fixed: same terminal triggers again after 10 min (command requested in the event) |
| Trigger marked seen on arrival | fixed: marked after a look with it ran (`test_a_refused_read_does_not_spend_the_trigger`) |
| Lock state unknown let looks through | fixed: unknown blocks looks; row and doctor say so (`test_unknown_lock_state_blocks_looks`) |
| L2 armed with no downloads watcher | fixed: refused with what + fix |
| Status row counted refused reads | fixed (`test_refused_read_is_not_shown_as_a_look`) |
| New offer dropped a late "Quero" on the older one | fixed: a real answer replaces "ignored" for 10 min (`test_late_yes_on_an_ignored_offer_still_runs`) |
| AppGate registered pending new apps | fixed when policy has `app_permission(app)` (fake has it; `test_metadata_gate_never_calls_authorize`); the real engine lacks it, so the fallback still calls `authorize()`: request to policy |

## Wave 3 follow-ups

| Item | Status | Evidence |
|---|---|---|
| foundation 1: `UserTyped`, `FullscreenChanged`, `WatchFor`, `LookChanged` from `core.events`, copies deleted | CHECKED | watch tests post the `core.events` classes and the handlers run (`test_service.py` typing, full screen, L2); `watch/events.py` re-exports `LookChanged` (same class) only for tray's import |
| foundation 2: read by `ScreenError.window_id`, `same_app` dropped | PROVEN in the proof daemon (W1) + CHECKED | `test_screen_error_reads_its_window_by_id` (desktop got `"w1"`, never the title), `test_screen_error_without_a_window_id_is_dropped` |
| foundation 3: same failed command once a day with `TerminalStateChanged.command` | CHECKED | `test_the_same_failed_command_counts_once_a_day`; empty `command` keeps the 10-min wait (`test_a_later_failure_in_the_same_terminal_triggers_again`). Shell fills `command` in its own wave 3 change, not run here |
| foundation 4: `ctx.backends.brain` directly | CHECKED | `_brain()` gone; pyright clean; looks and the accepted offer reach the brain (W1, unit tests) |
| policy: `isinstance(policy, PolicyQueries)` -> `app_permission(app)`, no `authorize()` fallback | PROVEN with the rig policy (W2) + CHECKED | W2: allowed firefox notification reaches the summary, blocked Slack does not; `test_metadata_gate_never_calls_authorize`, `test_without_the_policy_queries_nothing_is_noticed` (stub policy: no app noticed, `authorize()` never called). The real engine does not implement `PolicyQueries` yet |
| voice 19: ignore and log `WatchIntervalChanged` outside 10-3600 s | CHECKED | `test_watch_command_and_status_row`: 1 s and 7200 s ignored, interval stays 60 s, config keeps `"1m"` |
| capture: no listen offer on `CallStarted` | CHECKED (done in 72307d7) | W3: no notification during the call; `test_no_looks_during_a_call_lock_or_full_screen` |

Gate:

```
$ uv run pytest tests/unit/watch tests/test_import_boundaries.py tests/contract tests/unit/setup/test_tray.py -q
85 passed in 15.36s
$ uv run ruff check src/linux_jarvis/watch tests/unit/watch && uv run ruff format --check ...
All checks passed!
$ uv run pyright src/linux_jarvis/watch tests/unit/watch
0 errors, 0 warnings, 0 informations
```

Proof daemon (`/tmp/watch-proof/start.sh`, private session bus, rig + watch; the rig's
`error` command now posts `ScreenError(..., window_id=<the rig window id>)`), then
`/tmp/watch-proof/w3.sh`:

```
== W0 start
● Ligado há 3 s
  Olhar      a cada 1 min; o último foi há 2 s
brain calls: 1
== W1 ScreenError with window_id -> the look reads that window -> offer
{"id": 1, ..., "body": "The build failed because a module is missing; want me to look?", "buttons": ["", "Quero", "Agora não", "Não sugerir isso"]}
Trigger: screen in org.gnome.TextEditor: Build failed: ModuleNotFoundError
== W2 notifications: allowed firefox vs blocked Slack (AppGate via app_permission)
Notifications: 18:47 firefox: Upload failed: the server answered 500
Trigger: notification in firefox: Upload failed: the server answered 500
Slack in any summary: 0
== W3 call: no offer from watch, look held
new notifications during the call: 0
== W4 status
  Olhar      a cada 1 min; o último foi há 3 s
  Hoje: 0 pedidos, 1 sugestões, 0 recusadas
O Jarvis desligou.
$ grep -c '"level": "ERROR"\|Traceback' /tmp/watch-home/state/log/daemon.jsonl
0
```

Not proven: the real desktop posting `ScreenError` with `window_id`, the real policy engine's
`app_permission`, and shell's `command` field (each owner's wave 3 work).
