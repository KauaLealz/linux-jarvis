# Requests from schedule (wave 2: K09, K24 scheduling, K30, K31)

**Wave 3 status.** S-1 and S-7: replaced by the user's decision that every scheduled item
runs as a request (no prefix, no notify-only reminder); done in schedule, nothing left for
foundation. S-3, S-4, S-5: done (schedule uses them). See
`docs/dev/evidence/wave2-schedule.md`, "Wave 3 follow-ups".

Each request says what, why, and the exact change. The schedule module works around all of
them today.

## To foundation

### S-1. Tool description: say how to ask for a task instead of a reminder

**Done (wave 3), replaced by user decision 2:** there is no prefix. The tool description says `do` is the request to run; schedule submits every `do` as is.

`tools/schedule.py` docstring (part of `tests/contract/tool_schema.json`). Today `do` is only
"what to say or do". The backend reads a prefix in `do` (`schedule/briefs.py`):

- no prefix: a **reminder**. It sends a notification and a `Say`, with no Claude call, so it
  works offline (plan 1195).
- `task: ...`: a **routine**. When due, it runs as a request with origin `schedule` (plan
  1058-1060).
- `recipe: NAME`: runs a saved recipe (L3).

Claude cannot know the prefixes unless the description says so. Proposed text (adds about
110 characters; the budget has 320 left):

```
"""Reminders and scheduled tasks, instead of waiting. add: when (local ISO time or
"in 20m"), do (what to say; start with "task:" to run it as a request then, or
"recipe: NAME"), optional repeat (daily, weekdays, weekly, cron). list; cancel by id."""
```

Without this, "at 18h send the report" is only a reminder: nothing runs that the user did
not see coming, but L3 routines need the prefix. **L3 is not reachable end to end until this
lands**: the proof wrote the `task:` text by hand. The split itself (a plain `do` never calls
Claude) is a product decision for the user to confirm; see S-7.

### S-7. `docs/dev/deviations.md`: record the reminder/task split

**Done (wave 3), first bullet withdrawn:** the split no longer exists (user decision 2). The other two bullets still describe the code.

Please add under "Contracts":

```
- **Schedule: reminder or task by a prefix in `do`.** `schedule/api.py` and
  `ReminderDue` say core runs every `do` as a request. Instead a plain `do` is a reminder
  (notification and `Say`, no Claude, so it works offline, plan 1195); `task: ...` and
  `recipe: NAME` run as a request with origin "schedule", submitted by schedule itself
  (S-2). Claude learns the prefix from the tool description (S-1). Waiting for the user's ok.
- **Schedule asks GNOME for the lock state.** It reads `org.gnome.ScreenSaver.GetActive`
  before each delivery instead of trusting only `ScreenLocked` events, because at boot and
  right after a resume no event has arrived yet. What waits for the unlock is a paused job
  in schedule.db (`r1.held`), so it survives a restart.
- **The morning summary is not a reminder.** It is set in config.toml, so it is left out of
  the reminders list, the status count and cancel.
```

### S-2. `schedule/api.py` docstring: schedule submits, core does not

The docstring says "core runs its `do` text as a request". `core/api.py` and this wave's task
say that schedule calls `brain.submit(origin=SCHEDULE)` itself. Schedule does that now and
fills `ReminderDue.do` for tasks only. **Core must not run `ReminderDue.do`**, or every
routine runs twice. Please change the api.py text to: "the subsystem posts `ReminderDue`
(informational) and runs tasks itself through `brain.submit(origin="schedule")`".

### S-3. config.toml: a `[schedule]` section

**Done (wave 3):** the default exists and `briefs.morning_option` reads only `Config.get`. No `config.validate` check was added, so schedule keeps validating the value in doctor.

`Config.get("schedule.morning_summary")` raises `KeyError`, because the key is not among the
defaults. `briefs.morning_option` reads the file directly in the meantime. Please add to
`DEFAULT_TOML`:

```toml
[schedule]
morning_summary = "off"                    # "08:00" sends the morning summary every day
```

Then add a check in `config.validate`: the value must be `off` or `HH:MM` (regex
`^([01]?\d|2[0-3]):[0-5]\d$`). `briefs.parse_morning` already does the same check.

### S-4. `Backends`: annotate `brain` and `mcp`

**Done (wave 3):** the pyright ignore in `store.py` is gone.

`tools/backends.py` declares the attributes `shell` to `schedule`, but not `brain` and
`mcp`, which the `SLOTS` added. As a result, `ctx.backends.brain` gets a pyright
`reportAttributeAccessIssue`. Please add:

```python
brain: BrainBackend
mcp: McpBackend
```

`store.py` has a `# pyright: ignore[reportAttributeAccessIssue]` at that line. Remove it
afterwards.

### S-5. A "daemon ready" event

**Done (wave 3):** schedule resumes on `DaemonReady` (120 s fallback kept).

If reminders missed while the PC was off are delivered while the later subsystems (voice,
core) are still starting, their `ReminderDue` and `Say` events are lost. This was observed
in the proof run. Schedule now starts APScheduler paused. It resumes when, after a
`SubsystemStateChanged`, no subsystem is `STARTING`, or after 120 s.

Please post `DaemonReady()` (a new `Event` in `core/events.py`) at the end of
`Daemon._start_subsystems`. Schedule will then resume on that event instead.

### S-6. Who emits `Resumed`

Schedule listens to logind `PrepareForSleep(false)` on the system bus (`schedule/wake.py`,
dbus-fast) and posts `core.events.Resumed()`. Please record in `core/events.py` that schedule
emits it, so that no other module also listens to logind and posts a second event.

### I7 gaps (K31): `cli.py`

These were checked against a real socket server and the real CLI
(`tests/unit/schedule/test_i7_cli.py`). The two gaps are strict `xfail` tests.

- **I7-1.** `jarvis --json status` exits 2 ("No such option: --json"). `main()` removes
  `--json` only for requests, but the args it passes to typer still contain it. Fix: when
  `words[0]` is a command, move `--json` after the command name. `status` already has
  `--json`; commands without the option should ignore it, or typer will reject it.
- **I7-2.** With `--json`, errors raised before the first event (daemon not running,
  protocol error) go to stderr as text, and stdout stays empty. A script cannot parse
  them. Fix: in `run_request`, when `json_mode`, also print
  `{"ev": "done", "state": "failed", "error": exc.to_wire()}` on stdout. Keep the exit
  codes (3 = not running).
- **I7-3 (minor).** In `--json` mode the `ask` event is not printed, so a script never sees
  that a question was asked and answered "no" (no terminal). Fix: print the ask message,
  and then `{"ev": "answer", "id": ..., "value": ...}` with what the CLI answered.
- **I7-4 (minor).** `printf '' | jarvis --json` (an empty pipe) falls back to the human
  start/status screen. Fix: in JSON mode, print a `done` line with `bad_argument` instead.

Already working (proven): `echo text | jarvis --json` sends the request and prints one JSON
event per line. `cmd | jarvis "why?" --json` sends the piped text as `stdin` context. A
failed request in `--json` mode exits 1, and its last line carries `error`.

## To core

- See S-2: do not run `ReminderDue.do`.
  **Done (core, wave 3):** core never subscribes to `ReminderDue`
  (`test_core_never_runs_a_reminder`).
- For `origin=SCHEDULE`, the ask channel should be the notification with buttons. A
  question that gets no answer within 60 s becomes "no" (plan 1058-1060). Schedule passes
  that rule to Claude in `extra_context` (`briefs.task_context`).
  **Done (core, wave 3):** `submit` asks through `ctx.ask_channel(req)` (voice/setup register it).
- The answer of a scheduled request is spoken through core's usual `Say`. Schedule shows
  it in a notification ("Feito: ...") and keeps it with the job as `last`.

## To voice

- **Withdrawn (wave 3):** schedule no longer posts `Say`; core speaks the answer of the
  scheduled request. Was: speak the `Say(turn_id=None, ...)` events that schedule posts for reminders. They follow
  quiet hours like any other `Say`. With the screen locked, the text is only "You have a
  reminder."

## To desktop or watch (whoever owns `ScreenLocked`)

- Resolved in the fix pass, nothing needed: schedule now asks `org.gnome.ScreenSaver`
  itself (`schedule/lock.py`, read only) at start, before each delivery and on
  `ActiveChanged`. It still applies `ScreenLocked` events when they arrive (watch posts them
  in its in-progress work); both sources agree, since both read the same service.
