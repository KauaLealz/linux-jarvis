# linux-jarvis

A voice assistant daemon for Ubuntu/GNOME. `jarvisd` (a systemd user service) listens,
talks to Claude Code over ACP, and acts on the desktop through 11 tools that always pass
through a permission engine. The product plan is the source of truth for behaviour; line
numbers below ("plan NNN") point into it.

## Run

```sh
uv venv --system-site-packages --python /usr/bin/python3   # needs system PyGObject + Atspi
uv sync
uv run jarvis              # starts the daemon in the background, prints "● On."
uv run jarvis status       # status screen; --json for scripts
uv run jarvis quit         # stops the daemon
uv run pytest tests/<area> # test only what you touched
uv run ruff check && uv run ruff format --check && uv run pyright
```

- `JARVIS_HOME=/tmp/x` puts config, data, state and the socket under one directory. Use it
  for every manual run; it also makes `jarvis` start the daemon as a plain process instead
  of through systemd.
- `JARVIS_SUBSYSTEMS=none` (or `policy,memory`) limits which subsystems the daemon starts.
- `JARVIS_DEBUG=1` turns on debug logs. The daemon logs JSON lines to
  `$state/log/daemon.jsonl`.
- `JARVIS_INSTALL_ROOT=/tmp/y` moves the install root (`~/.local/share/linux-jarvis`) for
  installer dry runs and tests.
- Shell locale decides the CLI language (en or pt); tests force `en`.

## Map

| Module | Does | Owner |
|---|---|---|
| `brand.py` | the product name, slug, unit and socket names. The only place they live | foundation |
| `paths.py`, `config.py`, `i18n.py`, `errors.py` | XDG paths, `config.toml`, translated strings, user-facing errors (what + fix) | foundation |
| `protocol.py`, `server.py` | JSON-lines Unix socket protocol v1, peer identity, command registry | foundation |
| `subsystem.py`, `daemon.py` | Subsystem lifecycle, the three loops, sd_notify, watchdog | foundation |
| `cli.py`, `screens/status.py` | every `jarvis` command; status screen (plan 494-512) | foundation |
| `core/` | one request from start to end, ACP brain, context block (K03) | core |
| `prompts/` | base/watch/review instructions, verbatim from plan 3053-3210 | core |
| `policy/` | decision table, questions, action log, undo, `apps.toml` (K04) | policy |
| `setup/`, `tray/`, `screens/setup.py`, `screens/apps.py`, `packaging/install.sh` | first analysis, doctor, update, installer, tray (K05, K19, K28) | setup |
| `shell/` | `run` sandbox, command lists, tmux terminals, Claude Code hooks (K06) | shell |
| `memory/`, `screens/memory.py` | text-file memory, FTS index, recipes, review (K07, K24-K26) | memory |
| `integrations/mcp/` | the user's MCP servers and rules (K08) | integrations-mcp |
| `integrations/browser/`, `integrations/vault/` | tab addresses, links; rbw login and secret filter (K13, K14, K27) | integrations-browser-vault |
| `desktop/` | accessibility tree, acting on windows, portals, window capture (K10-K12) | desktop |
| `audio/` (not `capture/`) | mic, wake word, speech-to-text, speech, direct commands, hotkeys, quiet hours (K15-K18, K29) | voice |
| `audio/capture/` | app audio for `listen`, call names, summary (K20, K21) | capture |
| `watch/` | local watcher, proactive look, offers (K22, K23) | watch |
| `schedule/` | reminders, routines, morning summary (K09, K30) | schedule |
| `tools/` | the 11 tools and their runtime (plan 1745-1826) | see below |

Each package's `__init__.py` docstring lists its files, plan lines and K codes.

### Tool files

| File | Owner |
|---|---|
| `tools/run.py`, `tools/terminal.py` | shell |
| `tools/open.py`, `tools/look.py`, `tools/act.py` | desktop |
| `tools/listen.py` | capture |
| `tools/remember.py`, `tools/recall.py`, `tools/forget.py`, `tools/recipe.py` | memory |
| `tools/schedule.py` | schedule |

The tool files already work against the `api.py` protocols. Owners refine their tool's
body; the signature and description are part of the schema contract
(`tests/contract/tool_schema.json`, 5000-character budget).

## How a module plugs in

1. Write `<package>/service.py` with `create() -> Subsystem` (see `subsystem.py`). The
   daemon imports the module named in `daemon.SUBSYSTEMS`; until it exists the status
   screen shows "not built yet".
2. In `start(ctx)`: register socket commands with `ctx.commands.add(name, handler)`
   (names in `server.KNOWN_COMMANDS`), subscribe to `ctx.bus`, register your backend with
   `ctx.backends.register(slot, impl)`. Policy also calls `ctx.set_policy(engine)`; core
   calls `ctx.set_request_provider(fn)`; voice/setup call `ctx.set_ask_channel(origin,
   factory)` for questions of voice, schedule and offer requests (core reads
   `ctx.ask_channel(req)`).
   The daemon posts `DaemonReady` once every subsystem was tried.
3. GLib/D-Bus/Atspi work runs on `ctx.glib` (`await ctx.glib.run(fn, timeout=0.8)`);
   audio work runs on `ctx.audio_loop`. Cross-thread events go through `ctx.bus.post`.
4. Report health in `status()` (rows from `STATUS_ROWS`) and `doctor_check()`.
5. Strings: `i18n.register("<module>", {"en": {...}, "pt": {...}})` in your own module;
   write `{name}` where the product name goes. Every English key needs a Portuguese one
   (text for Claude stays English in both).
6. Policy: `ctx.policy` is the `PolicyEngine` (authorize, record). Only the real engine is
   also `PolicyQueries` (mode, deadline, `app_permission`) and `PolicyControls`
   (`change_mode`, `change_app`, `approve_list`): check with `isinstance`; the stub is
   neither ("policy is not running").
7. Events another module posts or reads live in `core/events.py` (ask foundation); an event
   only your module uses may live in your module.

## Shared contracts

These files belong to foundation. Wave owners read them and import them, and propose
changes in `docs/dev/requests/<owner>.md` (what, why, the exact signature):

`pyproject.toml`, `uv.lock`, `brand.py`, `paths.py`, `config.py`, `i18n.py`, `errors.py`,
`protocol.py`, `server.py`, `subsystem.py`, `daemon.py`, `cli.py`, `core/events.py`,
`policy/types.py`, `tools/__init__.py`, `tools/runtime.py`, `tools/result.py`,
`tools/backends.py`, every `*/api.py`, `memory/schema.sql`, `memory/db.py`,
`memory/migrations/*`,
`screens/status.py`, `tests/conftest.py`, `tests/fakes.py`, `tests/test_import_boundaries.py`,
`tests/contract/*`, `packaging/jarvis.service`.

Pure helpers everyone shares come through the contracts, never from acting internals:
`integrations/browser/api.py` (`host_of`, `is_private_window`, `site_keys`, `lookup_site`)
and `integrations/vault/api.py` (`image_must_be_refused`, `ElementInfo`).

New dependencies go through the same request file.

## Rules

- Acting modules (`desktop`, `shell`, `audio/capture`, `integrations/vault`,
  `integrations/browser`) are imported only by `linux_jarvis.tools`, and every action goes
  through `tools.runtime.authorized(action, perform)`. Others reach them with
  `await tools.call(name, args)` under `tools.runtime.using_request(req)`:
  - watch reads windows with `RequestContext(origin=Origin.OFFER, proactive=True)`;
  - voice direct commands run `tools.call("run", ...)` (`wpctl`, `playerctl`, `loginctl`);
  - one yes for a list (`policy.approve_list`) covers the steps run inside
    `tools.runtime.approving(token)`.
  `tests/test_import_boundaries.py` enforces the import rule.
- Tests run in isolation: `tests/conftest.py` gives each test its own `JARVIS_HOME`. Use
  `tests/fakes.py` backends and the stub policy. Tests stay off the live desktop: no real
  input, microphone, speakers, gsettings or GNOME extensions. Put tests in
  `tests/unit/<area>/` (with `__init__.py`); mark real-desktop tests `@pytest.mark.desktop`
  and audio tests `@pytest.mark.audio`.
- Secrets live in the keyring or rbw, never in files, logs or tests. Credentials objects
  are wiped after use.
- Commit only your own paths: `git add <your paths>` and Conventional Commits in English.
  Leave the shared working tree as you found it for others: no `git add -A`, `git stash`,
  `git reset` or `git checkout .`. Never push; hooks always run.

## Docs

- `docs/dev/deviations.md`: where the build differs from the plan, and why.
- `docs/dev/evidence/`: proof runs per wave (commands and output).
- `docs/dev/libraries-*.md`: verified library APIs (ACP/Claude Code, desktop and audio).
