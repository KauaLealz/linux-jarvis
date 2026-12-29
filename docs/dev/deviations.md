# Deviations from the plan

Where the build differs from the plan, and why. Add an entry when you deviate.

## Dependencies (wave 1, foundation)

- **sherpa-onnx-core is a direct dependency.** `sherpa-onnx` 1.13.8 declares the
  `-core` package in dynamic metadata that uv does not pick up; without it
  `import sherpa_onnx` fails with a missing `libonnxruntime.so`. Both are pinned to
  `>=1.13.8,<1.14`.
- **No `sdnotify` package.** `daemon.sd_notify` sends `READY=1`, `WATCHDOG=1`,
  `STOPPING=1` over the `NOTIFY_SOCKET` datagram socket with the standard library
  (a dozen lines, and it keeps the fast CLI path free of imports).
- **dbus-fast and numpy are direct dependencies.** The plan uses both (Window Calls and
  portals over D-Bus; audio buffers) but listed them only as transitive. Declaring them
  stops a sibling upgrade from removing them.
- **claude-agent-acp is not a Python dependency.** It is a binary the installer downloads
  (0.120.1 at the time of writing, see `docs/dev/libraries-claude.md`). The Python side
  is `agent-client-protocol==1.2.0`.
- **APScheduler 3.11 (`<4`), SQLAlchemy 2.1.** APScheduler 4 is still a pre-release with a
  different API; the plan's `SQLAlchemyJobStore` is the 3.x API.
- **typer pinned to 0.30.2.** 0.30.3 appeared during the build; it was not tested. Bump
  in a separate change.
- **pip-audit runs on the exported lock**
  (`uv export --no-hashes --no-emit-project > req.txt && pip-audit -r req.txt --no-deps --disable-pip`),
  because the venv uses system site packages and pip-audit would audit those too.
- **gitleaks is not installed** on this machine. The pre-commit hook runs it only when it
  exists.
- **libtmux is not used.** Plan 1446/1493 lists it for terminals; libtmux 0.70 is
  synchronous (`subprocess.run`) and has no event API, so shell runs `tmux -L jarvis ...`
  as asyncio subprocesses and reads one control-mode client per session. The dependency
  was dropped (wave 3).
- **`packaging` is a direct dependency** (`>=24`): `jarvis update` compares versions as
  PEP 440 (`0.1.0.dev0` < `0.1.0`). It was only transitive before.
- **ruff line length is 120** (the plan does not set one; 88 split most signatures).
  `docs/` is excluded from ruff, since the research notes carry illustrative snippets.

## Layout

- Shared modules at the package root: `brand.py`, `paths.py`, `config.py`, `i18n.py`,
  `errors.py`, `protocol.py`, `server.py`, `subsystem.py`.
- Added packages: `schedule/` (reminders and routines had no home in plan 1561-1586),
  `tray/` (K19), `audio/capture/` as a subpackage of `audio/` with its own owner, and
  `integrations/{mcp,vault,browser}/` as subpackages.
- Prompts live in `src/linux_jarvis/prompts/` (packaged with the wheel) instead of a
  top-level `prompts/`. The files keep the plan text verbatim, including the name
  "Jarvis"; `prompts.load()` swaps in `brand.NAME` and the user's name when loading.
- Each module plugs in through `<package>/service.py` with `create() -> Subsystem`.

## Contracts

- **Tool schema.** Optional string arguments default to `""` instead of `None`. With
  `None` every optional field turns into `anyOf [string, null]` and the 11 tools went over
  the 5000-character budget (6153 characters). Now 4788 (wave 3: `act` gained the
  `password` step, `schedule` says `do` is a request).
- **`remember(kind="rule")`** is classified as sensitive (it changes how Jarvis behaves
  later), so it asks in careful and balanced modes.
- **Protocol extensions** over plan 2482-2501: the client sends `{"cancel": true}` to stop
  a request (a second Ctrl+C exits with 130); `done` carries `data` or `error`
  (`{what, fix, code}`); extra events `log`, `line`, `state`; `ask` may carry `options`;
  streaming commands (`log -f`, `listen`) treat cancel as "close the screen".
- **A known command with no owner registered** answers "not part of this version yet"
  (`errors.not_built`) instead of "unknown command".
- **Peer identity outside systemd.** When the daemon is not in its service cgroup (a
  manual run), `from_jarvis` falls back to "is the peer a descendant of the daemon".
- **The CLI reads stdin only from a pipe or a file.** An inherited terminal or socket
  stdin that never closes would hang `jarvis "..."`.
- **`jarvis --json`** (I7): `--json` before a command goes to the command that has it
  (`jarvis --json status`); errors before the first event, and an empty pipe, are printed
  as a JSON `done` line on stdout (exit codes kept: 3 = not running); a question is
  printed with an `{"ev": "answer"}` line saying what the CLI answered.
- **The PolicyEngine contract stays two methods.** The real engine also implements
  `PolicyQueries` (mode, deadline, an app's permission, no side effects) and
  `PolicyControls` (change the mode or an app, one yes for a list), checked with
  `isinstance`; the stub implements neither, which callers read as "policy is not running".
- **One yes for a list** reaches every step through `tools.runtime.approving(token)`, which
  stamps `details["approved"]` on each action; policy checks turn, expiry and category.
- **Shared contract helpers re-exported from acting packages.** `integrations/browser/api.py`
  re-exports `host_of`, `is_private_window`, `site_keys`, `lookup_site`, and
  `integrations/vault/api.py` re-exports `ElementInfo` and `image_must_be_refused`. They
  are pure (stdlib only), so the contract keeps one implementation. The image check is a
  pure function, not a method of the `secrets` slot: it needs no vault.
- **Questions of voice, schedule and offer requests** go through
  `DaemonContext.set_ask_channel(origin, factory)`; without one installed, every question
  is a "no" (`NoAskChannel`).
- **`[schedule] morning_summary`** in config.toml (`"off"` or `"08:00"`): the plan's file
  (2521-2556) has no section for the morning summary (K30). A bad value does not make the
  whole file invalid; schedule's doctor names the line.
- **Every reminder is a request** (user decision, wave 3). `schedule` runs each due reminder
  itself with `brain.submit(do, origin="schedule")`; the reminder text is the request
  ("Remind the user to call Ana"). There is no notification-only reminder and no `task:` /
  `recipe:` prefix. `ReminderDue` is informational; core never runs it.
- **Window titles and the external-text mark** (user decision, wave 3). A browser or mail
  window title goes into the context quoted, on one line, at most 200 characters, and does
  not turn the external-text mark on; only reading the window's text turns it on.
- **`DaemonReady`** is posted once every subsystem of the list was tried; schedule waits
  for it before delivering reminders missed while the PC was off.
- **CLI help texts are English only.** Typer builds help before the language is known;
  everything the user sees at run time is translated.

## Database

- `memory/schema.sql` is the plan text plus three FTS5 triggers (`memories_ai`, `_ad`,
  `_au`) that keep the external-content index in sync, and the `schema_version` table.
  A stray form-feed from the plan's page break was removed.
- Migrations live in `memory/migrations/NNNN_name.sql`. `db.migrate` backs up the file
  (SQLite backup API) before upgrading an existing database, and refuses a database a
  newer version wrote (it says how to update or put the backup back).
- 0002 adds the index `memories_kind_about` (profile, app notes and app names are read by
  kind on every request); 0003 adds `turns.timings` (JSON, per-stage times, plan 2669-2670).

## Measurements

- **`jarvis stop` / `mute`: 44 ms** median from `.venv/bin/jarvis` (89 ms through
  `uv run`). The plan's requirement (under 0.1 s, plan 569) holds; its measured 0.02 s
  (plan 2500) does not: the Python interpreter alone takes 21 ms on this machine. The fast path
  imports only the standard library.
- **`jarvis status`: 278 ms**, under the 0.3 s requirement (plan 569) with little room,
  and above the plan's measured 0.16-0.19 s (plan 2501). Typer and rich imports dominate.

## Module choices (wave 2, recorded by foundation)

### core

- The fast `stop` stays the daemon's built-in (it cancels `ctx.current_request()`); core
  registers no `stop` command and also cancels on `StopRequested`.
- `<show>` blocks are separate `say` events with empty `text`; the CLI prints no empty line.
- The conversation cwd is `$state/claude`, an empty folder Jarvis controls, because the
  adapter applies the cwd's `.claude/settings*.json` and hooks.
- `JARVIS_ACP_ADAPTER` (full command line) overrides where the adapter is looked up (tests
  and the fake adapter `tests/unit/core/fake_adapter.py`).
- Piped stdin goes into the context as an `input:` block and turns the external-text mark on.
- The first sentence took 1.29-1.44 s with sonnet (plan budget 1.0 s for Claude's first
  sentence): see docs/dev/evidence/wave2-core.md.
- At 80-95 % of the plan, simple requests go to a separate haiku "quick conversation"
  instead of switching the main conversation's model per request (a switch rereads the
  whole conversation, plan 1687-1689). The quick one does not see the main one's turns.
- A change of `rules.md` restarts the conversation (new instructions) and resumes it with a
  summary of the last turns; the external-text mark carries over.
- The adapter's stderr goes to `$state/log/acp-YYYY-MM-DD.log`; files and `agent.log` lines
  older than 7 days are dropped at each (re)connect.
- The real adapter defers WebFetch/WebSearch behind ToolSearch even when they are in
  `tools` (seen 2026-12-28): a web request costs one extra ToolSearch round.

### policy

- apps.toml carries, besides `mode`, `[apps]`, `[sites]` (plan 1873-1890): `mode_until`
  (epoch) and `mode_before` (the timed mode's deadline the plan says the file keeps),
  `[logins]` (sites approved for vault login in auto mode, plan 368-370) and `[rules]`
  (harness rules `{tool, app, site, category, effect = "ask"|"block"}`; `effect = "allow"`
  is read and ignored: rules only tighten).
- The last applied state lives in `$state/policy/applied.toml`; edits made while the daemon
  was off are treated like live edits (loosening waits for a click).
- A "no" or a timeout is `Decision.REFUSED` with `decided_by` `"user"` / `"timeout"`; a yes
  is `ASKED`. Allowed proactive reads have `decided_by="proactive"`, one yes for a list
  `"user:list"`, a notification click `"user:click"`, a cancelled countdown `"user:cancel"`
  (the log shows `asked <summary>    you: cancel`).
- Loosening returns at once with "Click Allow on the notification ..." and applies on the
  click (60 s); the CLI does not wait.
- Writing inside `read_only_paths()` (the config dir, `$state/policy`) through a tool is
  `user_only`: only the harness writes its own config.
- **The locked screen refuses instead of waiting.** Plan 1915-1916 / 1134-1135 say requests,
  reads and the look wait for the unlock. Policy refuses them (`decided_by="locked"`),
  because holding a tool call open inside a Claude turn breaks the request time budget
  (plan 1587-1667). Waiting belongs where a request is born (voice holds its request).
- Sound commands while locked are one simple command only: `wpctl` (set-volume, set-mute,
  get-volume, status), `pactl` (set-sink/source-volume/mute), `playerctl` (play, pause,
  play-pause, stop, next, previous, volume, status), `amixer` (set, sset, get, sget); no
  shell characters, quotes or globs; category at most edit.
- Mode and deadline are one value: a later or removed deadline, or a looser mode to fall
  back to, is loosening (click; refused from Jarvis). Leaving a timed mode for one that is
  stricter now but looser after the deadline applies the stricter part at once.
- A new app in auto mode is announced once per app per daemon run; it stays new (listed as
  waiting) and nothing is written to apps.toml.

### shell

- A fourth Claude Code hook, `UserPromptSubmit` (besides Stop, Notification,
  PermissionRequest, plan 2073), tells the terminal state that Claude Code works again.
- More secret folders are hidden in the read box than plan 2027: other browsers, keyring,
  rbw, Bitwarden, password-store, cloud CLIs, `~/.claude`, `~/.docker`, `~/.config/gh`,
  `.netrc`, `.git-credentials`, `.claude.json`, `.npmrc`, `.pypirc`, `.pgpass`, `.my.cnf`,
  Flatpak and snap copies of browsers and password managers, and every listening Unix
  socket the box would see (`/dev/null` mounted over it). Secret-looking variables are
  removed before bwrap starts. Cost: +10.2 to +11.1 ms per command (plan's command: +9.2
  to +9.7 ms; target 4-9 ms).
- Readers with `changes=true` count as sensitive (plan 2055: not on any list);
  `echo`/`printf`/`tee` into a file count as edits.
- System queries (`ps`, `top -b`, `pgrep`, `ss`, `ip ... show`, `localsearch search`) run
  outside the box as the first stage of a pipe; the rest stays in the box. Ones that print
  secrets (`ps e`, `nmcli -s`, `systemctl show` without `-p`, `ss -K`) stay in the box.
- The box hides /tmp (plan 2025); files under /tmp are visible only under `cwd`, read-only.
- `.git/config` is sensitive when written but not mounted read-only (`git push -u` and
  `git fetch` write it).
- Missing protected folders are created empty before a write; a missing protected file
  (`~/.bash_profile`) is only classified, not mounted (an empty one would stop bash from
  reading `~/.profile`).
- Changes typed into a terminal are at least sensitive (plan 1757 says "the same category
  as run"): a terminal has no write box, no undo copy and no check after.
- The read box refuses a cwd under `/run`; `changes=true` still works there.
- A Claude Code terminal takes typed text only while idle (D2): `terminal send` to a busy
  one fails with `shell_cc_busy`.

### memory

- Search: when every word of a request matches more than 2000 items, memory ranks by
  "has every word / has some word" + recency + usefulness instead of bm25 (30-60 ms at
  50k). Rare words still use bm25.
- Journal: one line per finished request with the steps that worked, without the request
  text (conversation text stays 30 days, plan 952; the journal stays until deleted).
- Spoken rules (R3, plan 994-995): `remember(kind="rule")` writes `- <rule>` to rules.md
  after the yes (policy's question, or the rules file's own), so it enters every request.
  shortcut: always rules.md, never `rules/<app>.md`; a rule meant for one app applies
  everywhere, which is only stricter. Rules saved as memory items before this stay in
  corrections.md and enter a request only when they match it.
- Forgetting (M1) also deletes the jarvis.db backups and the saved Claude conversations
  that hold the item, whole files (they also hold the request in other words). Both kinds
  of file expire with `privacy.keep_conversations_days` like requests do.

### desktop

- A read prints at most 120 lines; the rest is "... N more. Use find to filter." (the plan
  gives the format but no number; chosen to stay near 900 tokens, plan 2298).
- `act` categories the plan does not spell out: `scroll`/`wait` = read (a container
  scroll that moves the pointer = edit); `at` = send_change; any click or key in GNOME
  Settings = send_change; `Salvar`/`Save` = edit.
- Chrome/Chromium/Electron are readable only when started with
  `--force-renderer-accessibility` (the plan's "read request" did not reproduce); an
  already running Chrome stays unreadable and `open`/`doctor` say so. Chrome's page fields
  have no EditableText, so `fill` there needs focus + paste.
- Images need Window Calls (frame geometry); without it `look(image=true)` is refused.
  The display scale is assumed to be 1.
- Without a reachable user systemd, `open` launches the app directly instead of
  `systemd-run --user --scope`.
- libatspi aborts the process when the accessibility bus is not reachable: desktop checks
  `org.a11y.Bus.GetAddress` first and fails to start (the daemon keeps running).
- The clipboard save/restore around a paste is text only.
- `act` runs on exactly the list `plan_act` classified and needs a `look` (or `open`) first.
- `keys` refuses GNOME Shell shortcuts (any `super`, `ctrl+alt+…`, `alt+F1…F12`,
  `alt+tab/esc/space/grave`, `Print`); a step holds one single-key shortcut and nothing
  else, only when a non-text element has the focus; each keys step re-reads the window
  and is refused when the focus makes it stricter than what was allowed.
- Portal mouse and keyboard only go to the window in front, checked before every click.
- Terminal panes inside other apps are never clicked, filled or typed into (known false
  positive: a menu item "Open in Terminal").
- `open` follows only `http`, `https` and `mailto` links.
- No `apps.toml` (first analysis left for later) = every app is new: desktop asks at each
  app's first window (plan 305).

### voice

- miniaudio plays with 3 periods of 20 ms (60 ms) because `buffersize_msec` is the callback
  period; the wake model runs with one ONNX thread and no spinning.
- Wake word by transcript until `jarvis_pt.onnx` exists (shortcut).
- The short-phrase prefix is a Piper "Teste de voz." clip (`audio/assets/prefix_pt.wav`,
  CC0 voice) instead of a recording.
- `pw-record` is used when `parec` is missing.
- edge-tts gets 1.4 s, not 1.5 s, so the local voice is heard within 1.5 s (V9 missed by
  0.02 s with the full 1.5 s).
- Without the echo-cancel module, talking over Jarvis pauses him only with a gate
  calibrated on the raw mic (headset), never by default.
- `voice.keep_model_loaded = false` frees Parakeet after 5 idle minutes (no number in the plan).
- Voice events (`WakeHeard`, `VoicePaused`, `VoiceResumed`, `ModeRequested`, `Heard`) stay
  in `audio/events.py`: only voice posts them, and core may import them (audio is not an
  acting package).

### watch

- Every trigger (failed command in a Jarvis terminal, error word in an allowed app's
  notification, window title or Claude Code hook) skips the 1-minute wait; only an error
  on screen (a `ScreenError`, or a new alert/dialog line with an error word) also skips
  the 10-minute offer limit (plan 2296). A trigger counts once a day, after a look ran.
- Change detection counts characters really added (line diff, then character diff) and
  keeps one baseline per window, the last 20 windows.
- The proactive look does not run while the screen lock state is unknown.
- An unanswered offer becomes `ignored` after 10 minutes or at the next offer. "Agora não"
  twice, or "Não sugerir isso" once, ends that kind; a kind is `<error|tip>:<app>`.
- The look summary starts with `user's language: pt|en` (Haiku answered in English
  otherwise).
- The `watch` socket command also takes `{"for": "download", "note": "..."}` (L2).
- Intervals from 10 s to 1 h are accepted.

### capture

- The O1 offer is the policy question of `listen start` itself (origin offer, asked by
  notification): one question offers, authorizes and is logged. Blocked apps are refused
  without a question.
- For PulseAudio-protocol clients `pipewire.sec.pid` is pipewire-pulse itself (PipeWire
  1.6.2): capture uses `application.process.id`, and the portal instance id for sandboxed
  pulse clients.
- parec gets `--raw` besides the plan's flags.
- Each Meet window is checked once through policy as a `look` read (site and window id);
  the reads every second after that go straight to the desktop backend.
- In a browser call capture records every stream of the calling process and warns when it
  plays more than one sound (which stream is the call's is not measured yet).
- A transcript counts as saved only when the action log shows a successful MCP write to
  Outline in the save turn.
- `listen read` returns up to 400 lines (long text goes to a file), so Claude can answer
  during the meeting (O7).

### schedule

- Schedule asks GNOME for the lock state (`org.gnome.ScreenSaver.GetActive`) before each
  delivery instead of trusting only `ScreenLocked`; what waits for the unlock is a paused
  job in schedule.db, so it survives a restart.
- The morning summary is set in config.toml, so it is not in the reminders list, the
  status count or cancel.

### setup

- "Re-run after each Ubuntu update" compares a fingerprint of `/etc/os-release` VERSION_ID,
  the kernel release and the mtime of `/usr/bin/gnome-shell` at daemon start.
- The first-run microphone line says "Microphone ready, Antonio's voice" (the plan's
  "Microfone ouvindo" needs voice running).
- rbw is installed by apt in step 2 when the user says they use Vaultwarden (sudo is
  allowed only in steps 2-3); step 9 only configures it.
- Window Calls is enabled through `org.gnome.shell enabled-extensions` (old value kept):
  `gnome-extensions enable` fails on Wayland until the next login.
- The tray icon runs in its own process (`python -m linux_jarvis.tray.indicator`, GTK 3),
  started with `systemd-run --user` so its clicks are not "from Jarvis".
- Installed layout: `~/.local/share/linux-jarvis/{venv -> versions/<v>/venv, versions/,
  src/, install.json}`; `JARVIS_INSTALL_ROOT` moves it for tests and dry runs.
- The fallback AppArmor profile for 24.04 is a renamed copy of Ubuntu's
  `bwrap-userns-restrict`, not a plain `userns` grant. Checked with
  `apparmor_parser -Q -K -S` on 26.04; never loaded on a real 24.04.
- `jarvis doctor --report` keeps only time, level, logger and exception type from the log,
  drops other subsystems' error text and check details, and masks app, MCP and project
  names in other subsystems' check names.
