# Requests from setup (K05, K19, K28)

## To policy (K04): the `apps` and `mode` commands the screens call

Done by policy; the screens now read policy's real reply (fix pass). Nothing left to do.
For the record, what the screens rely on:

```
{"cmd": "apps", "action": "list"} -> {"mode", "apps", "sites", "pending", "confirming", ...}
{"cmd": "apps", "action": "set", "apps": {...}, "sites": {...}, "first_run": bool}
  -> {"message", "changed", "pending"?}   # pending: true = a loosening waits for the click
{"cmd": "mode", "mode": "auto"} -> {"message", "mode", "until"|"pending"}
```

- `first_run=true` is sent only while apps.toml has no answer. `jarvis setup` run again
  starts from the saved answers and sends only the differences with `first_run=false`.
- When `pending` is true the screens print `message` instead of "Saved"/"Done".
- Tests run the real policy subsystem in the daemon process (`tests/unit/setup/run_daemon.py`);
  only `DesktopConfirmer` is replaced by a journal nobody clicks. Please keep
  `policy.ask.DesktopConfirmer` as the name `Engine` instantiates, or offer a hook.

## To foundation (K02) / desktop (K10-K12): an "input in use" event

The tray turns orange while the mouse and keyboard are in use (plan 1119). There is no
event for it, so `tray/service.py` infers it from `RequestStep(tool="act")` and keeps it
for 5 s or until `RequestDone`/`StopRequested` (marked `shortcut:`). Please add to
`core/events.py`:

```python
@dataclass(frozen=True, kw_only=True)
class InputInUse(Event):
    active: bool          # desktop posts True when it starts injecting input, False when done
```

**Done (setup, wave 3):** foundation added `core.events.InputInUse`; `tray/service.py` now
follows it (True = orange, False = back) and no longer guesses from `RequestStep(tool="act")`.
**Done (desktop, wave 3):** desktop posts `InputInUse(active=True)` when an `act` call
opens the RemoteDesktop portal session (portal mouse or keyboard) and `False` when that
session closes, also on failure or cancel. Element actions and direct text (Atspi) are not
mouse and keyboard, so they do not turn the tray orange. Unit test
`test_input_in_use_spans_the_portal_session`; no portal in the isolated session, so not
proven on a real portal.
`RequestDone`/`StopRequested` still turn the orange off, so a crash mid-input never leaves it
on. Desktop: please post it around every mouse/keyboard injection (requests/desktop.md
says "not done" yet); until then the icon never turns orange.

## To core (K03): where the installer puts the ACP adapter

- Binary: `paths.data_dir / "acp" / "claude-agent-acp"` (0.120.1, sha256 checked in
  step 5). `setup.doctor.acp_binary(paths)` returns that path.
- `CLAUDE_CODE_EXECUTABLE` is set by the drop-in
  `~/.config/systemd/user/jarvis.service.d/claude.conf` (the user's own Claude Code).

## To voice (K15-K18, K29): where the models are

Under `paths.models_dir` (step 8, each archive checked by sha256):
`silero_vad.onnx`, `hey_jarvis.onnx`, `sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8/`,
`vits-piper-pt_BR-faber-medium-int8/`. Shortcuts Super+J / Super+Shift+J are GNOME custom
keybindings that run `~/.local/bin/jarvis talk` and `jarvis stop` (step 7).

## To desktop, shell, voice: doctor checks already covered by setup

Setup's `doctor_check` covers: Ubuntu/GNOME/Wayland, toolkit-accessibility (fixable),
Window Calls installed/enabled/GNOME version (fixable), AppIndicator gir, tmux/bwrap/parec,
the bubblewrap box (runs `/usr/bin/true` in an empty box), Claude Code version and login,
the ACP adapter, model files, start at login (fixable), the two shortcuts. Please check the
live behaviour only (reading a window, the microphone stream, the ACP session) to avoid
duplicate lines.

## To foundation (K02): small contract notes

- `cli.py` `update`: the `# type: ignore[attr-defined]` on `from linux_jarvis.setup import
  update` can go; `setup/update.py` defines `run() -> int`.
- New environment variable `JARVIS_INSTALL_ROOT` (via `brand.env("INSTALL_ROOT")`): moves
  the install root (`~/.local/share/linux-jarvis`) for tests and dry runs. Please list it
  in `daemon.py`'s docstring / AGENTS.md "Run".
- `docs/dev/deviations.md` entries (I did not edit the shared file):
  - "Re-run after each Ubuntu update" uses a fingerprint of `/etc/os-release` VERSION_ID,
    the kernel release and the mtime of `/usr/bin/gnome-shell`, compared at daemon start.
  - The first-run microphone line says "Microphone ready, Antonio's voice" (the plan's
    "Microfone ouvindo" needs voice running; the analysis only sees PipeWire).
  - rbw is installed by apt in step 2 when the user says they use Vaultwarden (step 1
    asks), because sudo is allowed only in steps 2-3; step 9 only configures it.
  - Window Calls is enabled through `org.gnome.shell enabled-extensions` (old value kept),
    because `gnome-extensions enable` fails on Wayland until the next login.
  - The tray icon runs in its own process (`python -m linux_jarvis.tray.indicator`,
    GTK 3), started with `systemd-run --user` so its clicks are not "from Jarvis".
  - Installed layout: `~/.local/share/linux-jarvis/{venv -> versions/<v>/venv, versions/, src/, install.json}`.

## To foundation (K02): from the review fix pass

- **Declare `packaging` in `pyproject.toml`** (`packaging>=24`). `setup/update.py` uses
  `packaging.version.Version` to compare versions as PEP 440 (`0.1.0.dev0` < `0.1.0`). It is
  installed today only as a dependency of desktop-notifier and onnxruntime.
- **`memory/db.py` `migrate()`: refuse a newer database.** When `current_version(conn) >
  LATEST`, raise `JarvisError(what="The database was changed by a newer version of
  {name} ({current} > {latest}).", fix="Update again with: {slug} update, or put back the
  copy jarvis.db.v{latest}-*.bak next to it.")`. `jarvis update` already restores the copy
  the migration made when it rolls back; this protects the manual-rollback path.
- **Move `LookChanged` to `core/events.py`** (watch asked for it in requests/watch.md).
  `tray/service.py` and `tests/unit/setup/test_tray.py` import it from
  `linux_jarvis.watch.events` (marked `shortcut:`); change those two imports when it moves.
  **Done (setup, wave 3):** both import `core.events.LookChanged`; the shortcut is gone.
  Watch: post `core.events.LookChanged` (watch/service.py still imports its own copy from
  `watch/events.py`, a different class, so the tray misses looks until watch switches).
- `deviations.md`: the fallback AppArmor profile for 24.04 is a renamed copy of Ubuntu's
  `bwrap-userns-restrict` (bwrap gets userns; its children are stacked with a profile
  without capabilities), not a plain `userns` grant. Checked with `apparmor_parser -Q -K -S`
  on 26.04; never loaded on a real 24.04.
- `deviations.md`: `jarvis doctor --report` keeps only time, level, logger and exception
  type from the log, drops other subsystems' error text and check details, and masks known
  app, MCP and project names in other subsystems' check names.

## To capture (K20, K21): optional, for the tray

The tray's "Stop listening" is now always enabled (sending `listen off` with nothing
running is harmless). If you want it greyed out when nothing is captured, post an event in
`core/events.py` when a capture starts and ends (e.g. `CaptureChanged(active: bool, app)`);
`CaptureEnded` lives in `audio/capture/engine.py`, which the tray may not import.

## Wave 3 follow-ups (setup)

Status of the items other modules asked of setup:

- core.md 9 / capture.md 3 / shell.md "notify with buttons": **done by voice**
  (`audio/ask.py`: `NotificationAsk`, `choose`, `notify`; one button per option, no click in
  `question.timeout` = "no"; installed in voice's `start` with `ctx.set_ask_channel` for
  `SCHEDULE` and `OFFER`, and `VoiceAsk` for `VOICE`). Setup wrote the same channel in
  parallel and dropped it, so there is one. Core's `CoreBrain.submit` reads
  `ctx.ask_channel(req)` (core's wave 3 work in progress).
- voice.md 12 packages: done, `playerctl` added to step 2 (`pulseaudio-utils` was there).
- voice.md 13 model layout: done, **voice's names win**. Step 8 puts every file where
  `audio/models.py` reads it (`wakeword/hey_jarvis.onnx`, `parakeet-tdt-0.6b-v3-int8/`,
  `tts/vits-piper-pt_BR-faber-medium-int8/`) and ends with `models.verify` on the result.
  Setup's doctor takes its file list from `audio.models.FILES`.
- voice.md 14 shortcuts: done. Step 7 runs `audio.hotkeys.install(exe=~/.local/bin/jarvis)`
  in the installed venv; `--remove` runs `hotkeys.restore()` (shell fallback when the venv is
  gone). The list saved at install time is no longer written back, so shortcuts added later stay.
- voice.md 15 calibration: **not done**, see below.
- voice.md 16 echo cancel: nothing to build in setup. `jarvis doctor` already asks "Fix now?"
  for every fixable check and the daemon sends the yes to `voice.fix` (`cli._doctor`,
  `daemon._cmd_doctor`, `tests/unit/test_daemon.py`). Setup's doctor has no echo line.

## To voice (K17): the calibration step needs a real recorder and a trigger

`audio.calibrate.run(io, score, ...)` needs a `CalibrationIO` on the real mic and speaker
and a wake-word `score`; both live in the voice subsystem, and none exists yet ("code only
this wave"). Setup cannot build them (it may not open the mic). Proposal:

- voice: `talk` with `{"calibrate": true}` runs `calibrate.run` with the real IO, streams each
  prompt as a `say`/`show` event, saves `calibration.json`, and returns
  `{"warnings": [...], "confirm_threshold": ...}`;
- setup then adds one line to the first-run screen after the mode, only when the analysis
  found a microphone: "Calibrate the voice now (1 minute)? Enter / Esc later", which calls it.
  Plan 628-629 says "ao ligar a voz pela primeira vez"; if voice prefers to run it itself on
  its first start, setup drops this line.
