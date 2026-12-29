# Wave 2 evidence: schedule (K09 L1, K24 L3 scheduling, K30 L4, K31 I7)

Date: 2026-12-28. Real Claude calls: **0** (a fake brain stands in for core).

## Status per requirement

| Code | What | Status | Evidence |
|---|---|---|---|
| L1 | Create, list and cancel reminders | PROVEN | daemon run, sections 2 to 4 |
| L1 | Due on time: `ReminderDue`, notification, `Say` | SUPERSEDED (decision 2: every reminder is a Claude request) | section 2 ran the old notify-only path with a fake brain. Re-proven with real core: wave3-system.md (on time) |
| L1 | PC off at the due time: delivered at boot | SUPERSEDED (decision 2) | section 3 ran the old notify-only path. Re-proven with real core and real Claude: wave3-system.md, “PC off” (40 s late, a `schedule` turn after DaemonReady) |
| L1 | "que lembretes eu tenho?" lists them all | PROVEN | section 4 (tool `list` and socket `reminders`) |
| L1 | Relative and absolute times (`em 20 minutos`, `in 20m`, `às 15h`, `amanhã às 8h`, ISO) | PROVEN + CHECKED | daemon (`em 5 segundos`, `amanhã às 9h`, `às 18h`); 31 parse cases in `test_when.py` |
| L1 | Repeats: daily, weekdays, weekly, cron | PROVEN + CHECKED | daemon (`dias úteis`, `0 8 * * 1-5`); triggers in `test_when.py` |
| L1 | Locked screen: no details (plan 1117-1118), for reminders **and** routines | PROVEN | section 8: a stand-in `org.gnome.ScreenSaver` on a private bus; generic titles while locked, details after the unlock; `test_task_waits_for_unlock`, `test_lock_is_asked_at_delivery` |
| L1 | What waits for the unlock survives a restart and does not pile up | PROVEN + CHECKED | section 8 (quit and start at the lock screen); `test_held_reminder_survives_a_restart_at_the_lock_screen`, `test_a_repeating_routine_waits_once_while_locked` |
| L3 | Screen locks while a routine runs: the result is shown after the unlock | CHECKED | `test_screen_locks_while_the_routine_runs` (a fake brain cannot be locked mid-run in the daemon) |
| L1 | PC suspended: reschedule on resume (plan 2662-2663) | PROVEN (signal) / CHECKED (re-arm) | subscription to the **real** system bus: doctor ✓; a stand-in logind on a private bus: `test_logind_prepare_for_sleep_false_means_resumed`; clock-jump fallback test. The machine was not suspended (it is the user's desktop) |
| L1 | Status row "Lembretes 2; o próximo às 15h" (plan 506) | PROVEN | `jarvis status`: `Lembretes  3; o próximo às 18h`. Fix pass: the morning summary no longer counts (section 8: `Lembretes  nenhum` with it set) |
| L1 | Scheduling allows nothing in advance; a step that needs a yes and gets no answer does not happen | CHECKED | runs through `brain.submit(origin=SCHEDULE)` (section 5); the yes/no is policy's and core's job; the rule is stated in `extra_context` |
| L3 | Schedule a routine; it runs on time and shows what it did | SUPERSEDED (decision 2 removed the `task:`/`recipe:` prefixes; see wave3-system.md) | section 5 (old path): `task:` and `recipe:` ran through the brain, notification "Feito: ...". The `do` text was written by hand: Claude cannot ask for a routine until the tool description names the prefix (request S-1, a contract change) |
| L3 | A recipe's name is checked when it is scheduled | CHECKED | `test_recipe_routine_is_checked_and_shows_what_it_did` (FakeRecipes); memory is not built in the daemon run |
| L4 | Morning summary at the chosen time (`[schedule] morning_summary`) | PROVEN | section 6: the job fired at 17:25 and the brief went to the brain |
| L4 | Appointments, Plane tasks and e-mails that need a reply | CHECKED | the brief's text (`briefs.MORNING_REQUEST`, no fixed `/u/0/`: the account of the open tab); a real run needs core, MCP and browser (this wave: 0 Claude calls) |
| I7 | Text by pipe, output in JSON | PROVEN | section 7; plus `test_i7_cli.py` against a real socket and CLI |
| I7 | Gaps | NOT DONE (foundation) | `--json status` exits 2; JSON errors before the request; see requests I7-1 to I7-4 |
| L2 | "Me avisa quando o download acabar" | NOT DONE | version 0.4, not in K09 |

## Setup

```sh
H=/tmp/schedule-home; mkdir -p $H
dbus-daemon --session --nofork --nopidfile --address=unix:path=$H/bus &      # private session bus
python -I /tmp/schedule-proof/fake_notifyd.py unix:path=$H/bus $H/notifications.jsonl &  # records Notify
JARVIS_HOME=$H JARVIS_SUBSYSTEMS=schedule,proofcore DBUS_SESSION_BUS_ADDRESS=unix:path=$H/bus LANG=pt_BR.UTF-8 \
  .venv/bin/python -m tests.unit.schedule.proof_daemon &
```

`proofcore` (`tests/unit/schedule/proof_daemon.py`) is a stand-in core. It provides a fake
brain, a policy that allows read and edit, and `ask` that runs
`schedule {json}` through `tools.call("schedule", ...)`. It writes every event to
`proof-events.jsonl`. No notification reached the user's desktop. The system bus is the real
one; the schedule module only subscribes to `PrepareForSleep` there, which is read-only.

## 1. Status, before any reminder

```
$ jarvis status
● Ligado há 2 s
  ...
  Lembretes  nenhum
```

## 2. A reminder 5 s ahead, through the schedule tool

```
$ jarvis 'schedule {"action":"add","when":"em 5 segundos","do":"beber água"}'
✓ schedule add
scheduled r1 at 2026-12-28T17:22:19: beber água
proof-events.jsonl:
{"at": "17:22:19", "event": "ReminderDue", "reminder_id": "r1", "text": "beber água", "do": "", "late_seconds": 0.004492}
{"at": "17:22:19", "event": "Say", "turn_id": null, "text": "beber água", ...}
notifications.jsonl:
{"app": "Jarvis", "summary": "Lembrete", "body": "beber água"}
```

## 3. Daemon stopped before the due time, started after: delivered at boot

```
$ jarvis 'schedule {"action":"add","when":"em 6 segundos","do":"tirar o bolo do forno"}'
scheduled r4 at 2026-12-28T17:24:15: tirar o bolo do forno        # at 17:24:09
$ jarvis quit; sleep 12; <start again at 17:24:22>
{"at": "17:24:22", "event": "ReminderDue", "reminder_id": "r4", "text": "tirar o bolo do forno", "do": "", "late_seconds": 7.571598}
{"at": "17:24:22", "event": "Say", ... "text": "tirar o bolo do forno"}
{"app": "Jarvis", "summary": "Lembrete", "body": "tirar o bolo do forno"}
daemon log: "due r4 (reminder, 8 s late)"
```

The first attempt found a bug. The boot delivery ran while the next subsystems were still
starting, so `ReminderDue` reached no subscriber. The `Say` was posted after the
notification's await, and only that one arrived. The fix: APScheduler starts paused and
resumes when no subsystem is still starting (request S-5). The run above is after the fix;
`test_boot_delivery_waits_for_the_later_subsystems` covers it.

## 4. List, cancel, errors

```
$ jarvis 'schedule {"action":"add","when":"amanhã às 9h","do":"ligar para a Ana"}'
scheduled r1 at 2026-12-29T09:00: ligar para a Ana
$ jarvis 'schedule {"action":"add","when":"às 18h","do":"task: resumir os e-mails do dia","repeat":"dias úteis"}'
scheduled r2 at 2026-12-28T18:00 repeat weekdays: task: resumir os e-mails do dia
$ jarvis 'schedule {"action":"add","when":"in 2s","do":"recipe: backup-semanal","repeat":"0 8 * * 1-5"}'
scheduled r3 at 2026-12-29T08:00 repeat 0 8 * * 1-5: recipe: backup-semanal     # Tuesday 08:00, crontab weekdays
$ jarvis 'schedule {"action":"add","when":"quando der","do":"x"}'
✗ schedule add
reason: Não entendi o horário 'quando der' (not a time: 'quando der').
next: Use um horário como 15:00, 'em 20 minutos', 'amanhã às 8h' ou 2026-12-28T15:00.
$ jarvis status | grep Lembretes
  Lembretes  3; o próximo às 18h
$ jarvis 'schedule {"action":"cancel","id":"r3"}'
cancelled r3 at 2026-12-29T08:00 repeat 0 8 * * 1-5: recipe: backup-semanal
$ jarvis 'schedule {"action":"cancel","id":"r99"}'
reason: no reminder r99
next: List them first.
$ python -c "from linux_jarvis import protocol; print(protocol.call('reminders'))"
{"reminders": [{"id": "r2", ..., "repeat": "weekdays", "last": ""}, {"id": "r1", "do": "ligar para a Ana", ...}],
 "message": "r2  2026-12-28T18:00  weekdays  task: resumir os e-mails do dia\nr1  2026-12-29T09:00  ligar para a Ana"}
```

## 5. Routines (L3): a task and a recipe run as schedule requests

```
$ jarvis 'schedule {"action":"add","when":"em 3 segundos","do":"task: arrumar a pasta Downloads"}'
$ jarvis 'schedule {"action":"add","when":"em 4 segundos","do":"recipe: backup-semanal"}'
{"at": "17:24:35", "brain.submit": "arrumar a pasta Downloads", "origin": "schedule",
 "extra": "This request was scheduled by the user on 2026-12-28T17:24:32 to run at 2026-12-28T17:24:35; it is running now. The user may be away..."}
{"at": "17:24:36", "brain.submit": "Run the saved recipe 'backup-semanal' now with the recipe tool (action run, name backup-semanal)...", "origin": "schedule", ...}
{"app": "Jarvis", "summary": "Feito: arrumar a pasta Downloads", "body": "(fake brain) did: arrumar a pasta Downloads"}
{"app": "Jarvis", "summary": "Feito: receita backup-semanal", "body": "(fake brain) did: Run the saved recipe ..."}
```

## 6. Morning summary (L4) at the chosen time

```
$ printf '[schedule]\nmorning_summary = "17:25"\n' > $H/config/config.toml; <restart>
$ jarvis status | grep Lembretes
  Lembretes  3; o próximo às 17h25
$ jarvis doctor
  ✓ Arquivo de lembretes
  ✓ Sinal de suspender e voltar          # subscribed on the real system bus
{"at": "17:25:00", "event": "ReminderDue", "reminder_id": "morning", "text": "resumo da manhã", ...}
{"at": "17:25:00", "brain.submit": "Morning summary. Only read: do not send, create, change or delete anything.\n1. Appointments: open https://calendar.googl...", "origin": "schedule", ...}
{"app": "Jarvis", "summary": "Feito: resumo da manhã", ...}
```

## 7. I7: pipe and JSON

```
$ echo 'schedule {"action":"list"}' | jarvis --json
{"ev": "step", "ok": true, "text": "schedule list"}
{"ev": "say", "text": "r2 at 2026-12-28T18:00 repeat weekdays: ...\nr1 at ...\nmorning at 2026-12-29T17:25 repeat daily: resumo da manhã"}
{"ev": "done", "state": "done", "data": {"message": "..."}}
exit=0
$ printf '3 tests failed\n' | jarvis --json 'schedule {...add...}'    # piped text arrives as stdin context
$ jarvis --json status        -> exit 2 "No such option: --json"     (gap I7-1)
$ jarvis status --json        -> JSON, exit 0
$ JARVIS_HOME=/tmp/nobody jarvis --json "oi"  -> exit 3, error text on stderr, stdout empty (gap I7-2)
```

## 8. Fix pass: locked screen, held deliveries, morning summary out of the list

The reviewer found that a routine's title showed its text on the lock screen, that nothing
told schedule the screen was locked at boot or after a resume, and that what waited for the
unlock lived only in memory. Now `schedule/lock.py` asks GNOME's `org.gnome.ScreenSaver`
(`GetActive` at start, again before every delivery, and on `ActiveChanged`, read only). What
waits is a paused one-shot job in schedule.db (`r1.held`, or `r1.done` for a result).

Script: `/tmp/schedule-proof/run_lock_proof.sh`. Private session bus with the stand-in
notification server and `tests/unit/schedule/fake_screensaver.py` (lock state from a file);
`JARVIS_SUBSYSTEMS=schedule,proofcore`, fake brain, `morning_summary = "07:00"`.

```
== screen locked at boot (stand-in screen saver says GetActive=true)
  ✓ Arquivo de lembretes
  ✓ Estado da tela bloqueada
  ✓ Sinal de suspender e voltar
== status and list: the morning summary (07:00 in config.toml) is not a reminder
  Lembretes  nenhum
no reminders
reason: no reminder morning
next: List them first.
== add a reminder and a task, both due while locked
scheduled r1 at 2026-12-28T17:39:48: pagar o salário da Ana
scheduled r2 at 2026-12-28T17:39:49: task: mandar o relatório de salários para a Ana
-- notifications while locked:
{"app": "Jarvis", "summary": "Lembrete", "body": "Você tem um lembrete. Desbloqueie para ver."}
{"app": "Jarvis", "summary": "Tarefa agendada", "body": "Uma tarefa agendada roda quando você desbloquear a tela."}
-- held jobs in schedule.db:
[('morning', 0), ('r1.held', 1), ('r2.held', 1)]          # 1 = paused, waiting for the unlock
== quit at the lock screen, start again (still locked)
-- notifications after the restart (nothing new expected):
2
== unlock
{"app": "Jarvis", "summary": "Lembrete", "body": "pagar o salário da Ana"}
{"app": "Jarvis", "summary": "Feito: mandar o relatório de salários para a Ana", "body": "(fake brain) did: ..."}
-- events:
{"event": "ReminderDue", "reminder_id": "r1", ...}            # once, when it came due
{"event": "Say", "text": "Você tem um lembrete."}             # while locked
{"event": "ReminderDue", "reminder_id": "r2", ...}
{"brain.submit": "mandar o relatório de salários para a Ana", "origin": "schedule",
 "extra": "This scheduled request was created on 2026-12-28T17:40:26 to run at ..."}   # neutral wording
{"event": "Say", "text": "pagar o salário da Ana"}
-- held jobs left:
[('morning',)]
daemon log: "r1.held waits for the unlock" ... "due r1 (reminder, 8 s late, after the unlock)"
```

The first run of this script found one more bug: at a restart at the lock screen the held
jobs were released before the lock state was known, so the generic notice came twice.
Now they are released only when the screen saver says "unlocked" (or cannot be asked).

## Checks

```
$ uv run pytest -q tests/unit/schedule tests/test_import_boundaries.py tests/contract
101 passed, 2 xfailed in 9.01s         # fix pass; the 2 xfail are gaps I7-1 and I7-2 (strict)
$ uv run ruff check / ruff format --check  src/linux_jarvis/schedule src/linux_jarvis/tools/schedule.py tests/unit/schedule
All checks passed! / 19 files already formatted
$ uv run pyright src/linux_jarvis/schedule src/linux_jarvis/tools/schedule.py tests/unit/schedule
0 errors, 0 warnings, 0 informations
```

## Measured gotchas

- **APScheduler 3 cron weekdays:** 0 means Monday, so `"0 8 * * 1-5"` would run Tuesday to
  Saturday. `store.crontab_weekdays` converts crontab numbers (0/7 = Sunday) to names.
- **CronTrigger and microseconds:** "in 10m" daily with `start_date` carrying microseconds
  skips today (17:27:31.39 is later than 17:27:31). Fixed by truncating to the second.
- **The asyncio clock stops during suspend.** Timers run late by the time the PC slept,
  hence `scheduler.wakeup()` on resume.
- **desktop-notifier swallows send errors** and logs a traceback (`Notification failed`).
  It never raises to us.

## Wave 3 follow-ups

Date: 2026-12-28. Real Claude calls: **0** (the `proofcore` fake brain). Isolated run: a
private session bus with the stand-in notification server and screen saver, and
`DBUS_SYSTEM_BUS_ADDRESS` pointed at a missing socket (no logind, nothing on the real buses).
Script: `/tmp/schedule-w3.sh` (scratch, same setup as the lock proof above).

| Item | What changed | Status | Evidence |
|---|---|---|---|
| User decision 2 (replaces S-1, S-7) | Every due item runs `brain.submit(do, origin=SCHEDULE)`; `ReminderDue.do` is always filled (`MORNING_REQUEST` for the morning summary). The `task:` / `recipe:` prefixes, `parse_do`, `recipe_request`, the recipe-name check at add time and the notify-only path (`_remind`, its `Say`) are gone, with their strings | PROVEN | B and C below; `test_due_reminder_runs_as_a_schedule_request`, `test_prefixes_are_not_special` |
| Offline (plan 1195) | Without Claude, the "Did not finish" notification carries the `do` text, so the user is still reminded | CHECKED | `test_task_without_claude_says_how_to_fix` |
| Locked screen (plan 1117-1118) | A reminder now waits for the unlock like any request; the lock screen only shows "A scheduled task will run when you unlock the screen" | CHECKED | `test_locked_screen_hides_details_until_unlock`, `test_lock_is_asked_at_delivery`, `test_held_reminder_survives_a_restart_at_the_lock_screen` |
| S-5 | APScheduler starts paused and resumes on `core.events.DaemonReady`, or after 120 s | PROVEN | C below: boot delivery logged after "ready: 2 subsystems running" and reached the brain that `proofcore` registers after schedule; `test_boot_delivery_waits_for_daemon_ready`, `test_boot_delivery_resumes_anyway_after_the_wait` |
| S-3 | `briefs.morning_option(config)` is `config.get("schedule.morning_summary")`; the file fallback is gone. The value is still validated, in doctor | PROVEN | A and D below; `test_morning_summary_is_off_by_default`, `test_bad_morning_option_shows_in_doctor` |
| S-4 | No pyright ignore on `ctx.backends.brain` | CHECKED | pyright 0 errors |

```
== A. no [schedule] in config.toml: morning summary off by default, doctor quiet
  ✓ Arquivo de lembretes
== B. a reminder 5 s ahead runs as a schedule request
scheduled r1 at 2026-12-28T18:47:48: Lembre o usuário de beber água
-- events:
{"event": "ReminderDue", "reminder_id": "r1", "text": "Lembre o usuário de beber água", "do": "Lembre o usuário de beber água", "late_seconds": 0.007991}
{"brain.submit": "Lembre o usuário de beber água", "origin": "schedule", "extra": "This scheduled request was created on 2026-12-28T18:47:43 to run at 2026-12-28T18:47:48; it is running now. ..."}
-- notifications:
{"app": "Jarvis", "summary": "Feito: Lembre o usuário de beber água", "body": "(fake brain) did: Lembre o usuário de beber água"}
== C. daemon off at the due time; at boot it waits for DaemonReady (proofcore starts after schedule)
-- events after boot:
{"event": "ReminderDue", "reminder_id": "r1", "text": "Lembre o usuário de ligar para a Ana", "do": "Lembre o usuário de ligar para a Ana", "late_seconds": 3.367471}
{"brain.submit": "Lembre o usuário de ligar para a Ana", "origin": "schedule", ...}
-- notifications after boot:
{"app": "Jarvis", "summary": "Feito: Lembre o usuário de ligar para a Ana", "body": "(fake brain) did: Lembre o usuário de ligar para a Ana"}
-- daemon log order (second start):
"msg": "ready: 2 subsystems running"
"msg": "due r1 (3 s late)"
== D. bad morning option: doctor says what and how to fix
  ✗ Resumo da manhã
      schedule.morning_summary precisa ser off ou um horário como 08:00, não '8
      (the line wraps at the terminal width; `grep -A1` cut the rest)
```

Checks:

```
$ uv run pytest -q tests/unit/schedule tests/test_import_boundaries.py tests/contract
110 passed
$ uv run ruff check / ruff format --check  src/linux_jarvis/schedule src/linux_jarvis/tools/schedule.py tests/unit/schedule
All checks passed! / 19 files already formatted
$ uv run pyright src/linux_jarvis/schedule src/linux_jarvis/tools/schedule.py tests/unit/schedule
0 errors, 0 warnings, 0 informations
```

The status table above still describes wave 2. Rows that changed: L1 "Due on time" is now
`ReminderDue` + a schedule request + "Feito: ..." (no `Say` from schedule; core speaks the
answer). L3 end to end is no longer blocked by the prefix: any `do` runs as a request.
"A recipe's name is checked when it is scheduled" was removed with the `recipe:` prefix.
