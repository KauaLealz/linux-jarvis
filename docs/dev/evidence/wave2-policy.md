# Wave 2 evidence: policy (K04)

Requirements: P3, P5, P6, P7, I4, I5. Status per item at the end. Real Claude calls: 0.

## How the proofs ran (safe channel)

Everything ran inside `dbus-run-session` (a private session bus), with
`JARVIS_HOME=/tmp/policy-home*`, `LANG=C`, and only the policy subsystem. The
notification that loosening needs went to a stand-in `org.freedesktop.Notifications`
server on that private bus (`tests/unit/policy/fake_notifications.py`), never to the
user's screen. The "click" is the `ActionInvoked` D-Bus signal that GNOME Shell sends
when a button is pressed, emitted by the stand-in server. desktop-notifier 6.3 received
it and ran the button callback (this was "unverified" in libraries-desktop-audio.md §11).

Proof 1 script (`/tmp/policy-proof/run.sh`, run as `dbus-run-session -- run.sh`):

```sh
export JARVIS_HOME=/tmp/policy-home JARVIS_SUBSYSTEMS=policy LANG=C LC_ALL=C
python tests/unit/policy/fake_notifications.py "$N" &      # private notification server
jarvis; jarvis mode careful; jarvis status; jarvis mode auto --for 1h; jarvis status
cat "$N/notifications.jsonl"; echo Allow > "$N/click"       # simulate the click
jarvis status; jarvis mode careful
systemd-run --user --scope --unit=jarvis-terminal-proof$$ jarvis mode auto   # a Jarvis terminal unit
jarvis log; jarvis quit
```

Proof 2 (`/tmp/policy-proof/run2.sh`) runs the real daemon with policy plus a proof-only
subsystem (`/tmp/policy-proof/probe.py`). The probe registers a stand-in shell backend
that really edits a file and keeps an undo copy in `$state/undo` (what the shell owner
does), and makes one `tools.call("run", {"command": "sed -i s/before/after/ FILE",
"changes": true})`: the real tool path, `tools.runtime.authorized` -> policy -> record.

## Proof 1 output: mode, click, from_jarvis, log
```text
bus: unix:path=/tmp/dbus-E4bIDKZRvh,guid=e88c79afe99526f67ece719b6b32c6ac

$ .venv/bin/jarvis
● On. Mode Balanced, not watching.
[exit 0]

$ .venv/bin/jarvis mode careful
Mode Careful, from the next action.
[exit 0]

$ .venv/bin/jarvis status
● On for 0 s

  Mode        Careful        
  Waiting     nothing        
[exit 0]

$ .venv/bin/jarvis mode auto --for 1h
Click Allow on the notification to switch to Autonomous until 18:29. Nothing changes until then (60 s).
[exit 0]

$ .venv/bin/jarvis status
● On for 1 s

  Mode        Careful                             
  Waiting     ! 1 change(s) waiting for your click
[exit 0]

--- notification received by the (private) server:
{"id": 1, "app": "Jarvis", "summary": "Switch Jarvis to Autonomous mode?", "body": "Mode Careful → Autonomous until 18:29", "buttons": ["", "Allow", "Cancel"], "urgency": 2, "timeout": 60000}

--- simulate the click on Allow (ActionInvoked signal on the private bus)

$ .venv/bin/jarvis status
● On for 2 s

  Mode        ! Autonomous until 18:29
  Waiting     nothing                 
[exit 0]

$ .venv/bin/jarvis mode careful
Mode Careful, from the next action.
[exit 0]

--- from a Jarvis terminal unit (transient scope jarvis-terminal-proof1465492):

$ systemd-run --user --scope --quiet --unit=jarvis-terminal-proof1465492 -E JARVIS_HOME -E LANG -E LC_ALL .venv/bin/jarvis mode auto
What happened: Loosening permissions is refused when the request comes from Jarvis or one of its terminals.
How to fix: Run the command yourself in your own terminal, or use the tray icon.
[exit 1]

$ .venv/bin/jarvis log
17:29   did       mode → Careful
17:29   did       mode → Autonomous until 18:29    you: yes
17:29   did       mode → Careful
17:29   refused   mode → Autonomous    came from Jarvis itself
[exit 0]

$ .venv/bin/jarvis quit
Jarvis is off.
[exit 0]
```

## Proof 2 output: log -f, undo, careful at once, apps
```text
$ jarvis log -f   (in the background, output below)
--- one 'run' tool call with changes=true (tools.call -> policy -> stand-in shell)
tool result: exit: 0

$ cat /tmp/policy-proof/notes.txt
after
[exit 0]

$ .venv/bin/jarvis undo
Put /tmp/policy-proof/notes.txt back as it was.
[exit 0]

$ cat /tmp/policy-proof/notes.txt
before
[exit 0]

$ .venv/bin/jarvis undo
Nothing to undo.
[exit 0]

$ .venv/bin/jarvis mode careful
Mode Careful, from the next action.
[exit 0]
--- the same edit again, now in careful mode (the probe request has no one to ask: NoAskChannel)
tool result: ok: false
reason: no answer (a question waits 60 s), so the answer is no
next: Tell the user it was not allowed and stop. Do not try another way.

$ cat /tmp/policy-proof/notes.txt
before
[exit 0]

$ .venv/bin/python -c from linux_jarvis import protocol; print(protocol.call('apps', action='set', name='whatsapp', permission='blocked')); print(protocol.call('apps'))
{'message': 'Done: whatsapp: blocked.', 'changed': 1}
{'mode': 'careful', 'mode_until': None, 'mode_before': None, 'apps': {'whatsapp': 'blocked'}, 'sites': {}, 'pending': [], 'confirming': [], 'problems': []}
[exit 0]
[log -f exit 0]

--- jarvis log -f output:
17:29   did       run sed -i s/before/after/ /tmp/policy-proof/notes.txt
17:29   undid     run sed -i s/before/after/ /tmp/policy-proof/notes.txt
17:29   did       mode → Careful
17:29   asked     run sed -i s/before/after/ /tmp/policy-proof/notes.txt    no answer (= no)
17:29   did       whatsapp: blocked

$ .venv/bin/jarvis log
17:29   did       run sed -i s/before/after/ /tmp/policy-proof/notes.txt
17:29   undid     run sed -i s/before/after/ /tmp/policy-proof/notes.txt
17:29   did       mode → Careful
17:29   asked     run sed -i s/before/after/ /tmp/policy-proof/notes.txt    no answer (= no)
17:29   did       whatsapp: blocked
[exit 0]

$ .venv/bin/jarvis quit
Jarvis is off.
[exit 0]
```

## Proof 3 output (fix pass): a timed mode cannot be stretched from Jarvis; Ctrl+C on log -f

`/tmp/policy-proof/run3.sh`, run as `dbus-run-session -- run3.sh` (private bus, stand-in
notification server, `JARVIS_HOME=/tmp/policy-home3`, `JARVIS_SUBSYSTEMS=policy`). The
user's terminal asks for auto for 1 h and the click is simulated; then two transient
`jarvis-terminal-*` scopes (what Jarvis's own terminals look like) try to drop the
deadline and to push it to 1000 h. Both are refused with no notification, the deadline in
apps.toml is unchanged. Then `kill -INT` goes to the `jarvis log -f` client (Ctrl+C):
it exits 0 and `jarvis status` shows the daemon still on.

```text

$ .venv/bin/jarvis
● On. Mode Balanced, not watching.
[exit 0]

$ jarvis log -f   (in the background, pid recorded; output below)

$ .venv/bin/jarvis mode auto --for 1h
Click Allow on the notification to switch to Autonomous until 18:40. Nothing changes until then (60 s).
[exit 0]

--- simulate the click on Allow (ActionInvoked on the private bus)

$ .venv/bin/jarvis status
● On for 2 s

  Mode        ! Autonomous until 18:40
  Microphone  – not built yet         
  Watch       – not built yet         
  Listening   – not built yet         
  Claude      – not built yet         
  MCPs        – not built yet         
  Reminders   – not built yet         
  Waiting     nothing                 
[exit 0]

--- from a Jarvis terminal unit (jarvis-terminal-proof1526389): drop the deadline, then push it to 1000 h

$ systemd-run --user --scope --quiet --unit=jarvis-terminal-proof1526389-a -E JARVIS_HOME -E LANG -E LC_ALL .venv/bin/jarvis mode auto
What happened: Loosening permissions is refused when the request comes from Jarvis or one of its terminals.
How to fix: Run the command yourself in your own terminal, or use the tray icon.
[exit 1]

$ systemd-run --user --scope --quiet --unit=jarvis-terminal-proof1526389-b -E JARVIS_HOME -E LANG -E LC_ALL .venv/bin/jarvis mode auto --for 1000h
What happened: Loosening permissions is refused when the request comes from Jarvis or one of its terminals.
How to fix: Run the command yourself in your own terminal, or use the tray icon.
[exit 1]

--- lines in the private server's notifications.jsonl: one notification (from the user's terminal) + its click
2

$ .venv/bin/jarvis status
● On for 2 s

  Mode        ! Autonomous until 18:40
  Microphone  – not built yet         
  Watch       – not built yet         
  Listening   – not built yet         
  Claude      – not built yet         
  MCPs        – not built yet         
  Reminders   – not built yet         
  Waiting     nothing                 

  Today: 0 requests, 0 offers, 2 refused
[exit 0]

$ grep -E mode|until|before /tmp/policy-home3/config/apps.toml
# Permissions. Written by the harness; change them with: jarvis mode, jarvis apps
mode = "auto"
mode_until = 1798494000.1771593
mode_before = "balanced"
[exit 0]

$ kill -INT 1526444   (Ctrl+C on the jarvis log -f client)
[log -f exit 0]

--- jarvis log -f output:
17:40   did       mode → Autonomous until 18:40    you: yes
17:40   refused   mode → Autonomous    came from Jarvis itself
17:40   refused   mode → Autonomous until 09:40    came from Jarvis itself

$ .venv/bin/jarvis status
● On for 3 s

  Mode        ! Autonomous until 18:40
  Microphone  – not built yet         
  Watch       – not built yet         
  Listening   – not built yet         
  Claude      – not built yet         
  MCPs        – not built yet         
  Reminders   – not built yet         
  Waiting     nothing                 

  Today: 0 requests, 0 offers, 2 refused
[exit 0]

$ .venv/bin/jarvis quit
Jarvis is off.
[exit 0]
```

## Tests and checks

```text
$ uv run pytest tests/unit/policy tests/test_import_boundaries.py tests/contract tests/unit/test_policy_types.py -q
79 passed in 4.14s      (fix pass; was 70)
$ uv run ruff check src/linux_jarvis/policy tests/unit/policy      -> All checks passed!
$ uv run ruff format --check src/linux_jarvis/policy tests/unit/policy -> 17 files already formatted
$ uv run pyright src/linux_jarvis/policy tests/unit/policy         -> 0 errors, 0 warnings
```

`tests/unit/policy/test_promises.py` walks the 4032 combinations (category 7 x mode 3 x
app permission 4 [allowed, on_request, blocked, new] x origin 4 x rule 3 [none, a rule
that asks, a rule that tries to allow] x external text 2 x proactive 2) through
`Engine.authorize` and asserts the nine promises listed in its docstring, plus that every
kind of decision appears (not vacuous). Block rules are covered by the rule tests in
test_engine.py.

## Status

| Code | Status | Evidence |
|---|---|---|
| P3 three modes, change later, with a deadline | PROVEN | proof 1: `mode careful` at once, `mode auto --for 1h` -> "Autonomous until 18:29" after the click; proof 2: the next edit after `mode careful` was asked; proof 3: the deadline cannot be removed or pushed back from a Jarvis terminal. Falling back at the deadline: CHECKED (test_timed_mode_falls_back_to_the_mode_before, injected clock); later/removed deadline and looser fallback by hand edit: CHECKED (test_a_hand_edit_that_extends_the_deadline_waits_for_the_click, test_leaving_a_timed_mode_...) |
| P5 tighten at once, loosen needs a click | PROVEN | proof 1: pending until the ActionInvoked click; refused from a `jarvis-terminal-*` scope ("came from Jarvis itself"); proof 3: also for `mode auto` / `mode auto --for 1000h` while in auto until 18:40. Descendant-of-daemon refusal over the socket: CHECKED (test_service). apps.toml hand edits (tighten now, loosen waits, reverted on cancel): CHECKED |
| P6 every action in the log with the decision | PROVEN | proof 2: `jarvis log` shows the tool call, the undo, the question and its answer; decision/decided_by columns: CHECKED |
| P7 undo the last action | PROVEN for an edited file (proof 2). Move, trash, config.toml, gsettings, forgotten memory, "sent message has no undo": CHECKED (test_undo, test_service) |
| I4 `log -f` live | PROVEN | proof 2: the action, the undo, the question with "no answer (= no)" streamed live; proof 3: the mode change and both refusals streamed live, `kill -INT` on the client -> exit 0, then `jarvis status` shows the daemon on. Yes-then-failed shows "failed ... you: yes" and a cancelled countdown shows "asked ... you: cancel": CHECKED (test_a_yes_then_a_failure_..., test_a_cancelled_countdown_...) |
| I5 questions with the real fields | CHECKED | test_question_shows_the_real_fields: Action, App, Site + the tool's own fields (To, Subject...), 60 s, yes/no. Not seen in a real terminal: no requester (core) exists yet to ask through the CLI |
| Countdown 10 s in auto | CHECKED | test_auto_countdown_runs_unless_cancelled; closed early = cancel |
| Locked screen, open question freezes act, private windows, autostart files, own config | CHECKED | test_engine.py; a sound command with more after it (`; && $( )`, other subcommands) is refused while locked (test_locked_screen_refuses_a_sound_command_with_more_after_it). Locked = refuse, not wait: deviation, requested |
| Site rules match subdomains | CHECKED | test_a_site_rule_covers_its_subdomains |
| New app in auto: tells once | CHECKED | test_new_app_in_auto_is_told_once (in memory per daemon run: shortcut) |
| Recipe one-yes / end-of-meeting list | CHECKED | approve_list tests |
| 30-day purge | CHECKED | test_log_purges_after_30_days, test_purge_also_removes_old_undo_copies (undo copies in `$state/undo` go too); runs at start and every 6 h |
| Retention of turns/offers (30 days) | NOT DONE | owned by core and watch; requested |

Tools present: `gio`, `dbus-run-session`, `systemd-run` yes. Not needed here: tmux,
parec, rbw, gitleaks.

## Wave 3 follow-ups

Seven requests from other owners, applied in `src/linux_jarvis/policy/` (types.py
untouched). Every item is marked **Done (policy, wave 3)** in its request file.

| Request | What changed | Status |
|---|---|---|
| core 7-8, desktop foundation 2, watch "To policy" | `Engine` is `PolicyQueries`: `mode`, `mode_until` (already past a timed mode's deadline, before the poll applies it), `app_permission(app, site=None)` = stricter of the app entry and the most specific `[sites]` entry, None = new app; no refresh, no new-app record, no log line. `isinstance(Engine(...), PolicyQueries)` asserted next to `PolicyControls` | CHECKED (test_queries_read_the_mode_and_the_strictest_entry_without_side_effects, test_the_stub_is_not_a_running_policy) |
| capture policy 2 (O6) | A grant with `turn_id=None` covers only its listed MCP items: one write per item, `details["server"]` = item `app`, category <= item's, before `GRANT_SECONDS`, token required | CHECKED (test_end_of_meeting_list_is_approved_as_a_whole, test_the_meeting_grant_covers_only_its_listed_items; hand check below). O6 itself still open: core's `submit(approved=)` is not in core yet, and capture's xfail builds the write without the token |
| browser-vault D | Site entry via `integrations.browser.api.lookup_site` (most specific key wins) in `authorize` and `app_permission`. A browser window with `site=None` counts as `on_request` (runs inside a request, never read on its own) | CHECKED (test_the_most_specific_site_entry_wins, test_a_browser_window_with_an_unknown_address_is_not_allowed_through_the_app) |
| mcp 7b | `Rule.server` matched against `details["server"]`; apps.toml takes it in `[rules]` and in named `[[rules]]` entries (an unnamed one is a reported problem, not silently dropped) | CHECKED (test_a_rule_can_target_one_mcp_server, test_a_rules_entry_without_a_name_is_reported) |
| memory 8 | `jarvis undo` on a `forget` row says the item cannot be restored and points to `jarvis memory`; the `memory_item` restore code is gone | PROVEN (proof 4) |
| shell undo payload | `{"steps", "complete"}` applied in order, one command per step through `tools.call("run", ...)` under a CLI request; checks first (copy inside the undo dir, no overwrite); a failing step stops and says how far it got; the steps are logged with `{"undoing": <id>}` so the next undo skips them | PROVEN for restore + move (proof 4); gsettings, trash, untrash command lines CHECKED (test_shell_steps_run_in_order_as_commands); never run for real (no gsettings, no real trash) |
| desktop policy 3 | "Waiting" row counts `AppWindowOpened(is_new=True)` and drops the app on `change_app`; a proactive read no longer adds an app | CHECKED (test_waiting_row_counts_new_app_windows_until_the_answer, test_the_watcher_never_puts_an_app_on_the_waiting_row) |

### Proof 4: `jarvis undo` against the real daemon, policy and shell subsystems

Isolated: `JARVIS_HOME=/tmp/jv-w3 JARVIS_SUBSYSTEMS=policy,shell`, files under
`/tmp/jv-w3/work`. The two action rows were seeded with `ActionLog.insert` (no memory or
Claude subsystem running); the undo itself ran through the socket, the policy engine, the
`run` tool and shell's real sandbox.

```text
$ jarvis undo            # last row: tool=forget
“forget m17” cannot be undone: a forgotten item cannot be restored, because forgetting deletes every copy. Changes made by the memory review are undone in jarvis memory.
[exit 0]

# row 2: run make-notes, undo = {"steps": [{"restore": <undo>/0-notes.txt, "to": work/notes.txt},
#                                          {"move": work/new/a.txt, "to": work/a.txt}], "complete": true}
$ jarvis undo            # today's CLI sends no tty: the step that needs a yes is refused
What happened: Undid 0 of 2 changes, then a step failed: no answer (a question waits 60 s), so the answer is no
How to fix: Put the rest back by hand; jarvis log shows what the command changed.
[exit 1]

# the same command over the socket with tty=True, answering the question yes
?  Allow this? run cp -pf -- /tmp/jv-w3/state/undo/20261228-1-1/0-notes.txt /tmp/jv-w3/work/notes.txt
  answered yes
done: done {'message': 'Put back 2 change(s).', 'undone': True, 'action': 2}
after: notes=before; a.txt: moved; new/: []

$ jarvis log | tail -3
18:55   did       run cp -pf -- /tmp/jv-w3/state/undo/•••/0-notes.txt /tmp/jv-w3/work/notes.txt    you: yes
18:55   did       run mv -n -- /tmp/jv-w3/work/new/a.txt /tmp/jv-w3/work/a.txt
18:55   undid     run make-notes
$ jarvis undo            # skips the steps (undoing: 2) and the undone row: back to the forget
“forget m17” cannot be undone: ...
actions: (3..6, 'run', ..., '{"undoing": 2}'), (7, 'undo', 'edit', 'auto', 'user', '{"undid": 2}')
```

Shell classifies the `cp` back as sensitive, so restoring a copy always asks. `jarvis
undo` must stream questions to the terminal (requests/policy.md item 7) before the CLI can
answer it; until then such a step is refused and the message says so.

### Hand check: the meeting grant on the save turn (O6, policy side)

```text
as capture's test writes it (no token): False user questions: 2
with core's stamp (approved=token): True user:list questions: 1
second write on the one item: False user
```

### Checks

```text
$ uv run pytest tests/unit/policy tests/unit/test_policy_types.py tests/test_import_boundaries.py tests/contract -q
94 passed in 4.05s
$ uv run pytest tests/unit tests/test_import_boundaries.py tests/contract -q   (whole unit suite, others mid-edit)
1103 passed, 1 xfailed in 117.10s
$ uv run ruff check / ruff format --check (policy paths)  -> All checks passed! / 18 files already formatted
$ uv run pyright src/linux_jarvis/policy tests/unit/policy tests/unit/test_policy_types.py -> 0 errors
```

Missing system tools (not needed by these items): tmux, parec, rbw, gitleaks, espeak-ng.
