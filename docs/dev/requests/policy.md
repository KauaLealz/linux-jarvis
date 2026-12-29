# Requests from policy (K04)

Policy installs `linux_jarvis.policy.engine.Engine` with `ctx.set_policy`. Other modules
reach it as `ctx.policy` / `tools.runtime.host().policy` (typed `PolicyEngine`); the
extras below are on `Engine` and need `isinstance(ctx.policy, Engine)` until the contract
grows them.

## Foundation (contracts)

1. **`PolicyEngine.approve_list`** in `policy/types.py`:
   `async def approve_list(self, title: str, items: Sequence[Action], ctx: RequestContext, *, meeting: bool = False) -> str | None`.
   One yes for a list of steps shown together (plan 1110-1111, 781). Returns a token;
   steps pass it as `Action.details["approved"]`. Only `meeting=True` (the end-of-meeting
   list) also covers text written by someone else (plan 1107-1108). StubPolicy returns None.
2. **`Action.details["private"]`**: `tools/look.py`, `tools/act.py`, `tools/open.py` should
   pass `details={"private": win.private, ...}`. The tools already refuse private windows;
   policy refuses them too (defense in depth) but only sees the flag in `details`.
3. **deviations.md** entries (I cannot edit it):
   - apps.toml carries, besides `mode`, `[apps]`, `[sites]` (plan 1873-1890):
     `mode_until` (epoch) and `mode_before` (the timed-mode deadline the plan says the file
     keeps), `[logins]` (sites approved for vault login in auto mode, plan 368-370) and
     `[rules]` (harness rules `{tool, app, site, category, effect = "ask"|"block"}`; an
     `effect = "allow"` is read and has no effect: rules only tighten).
   - The last applied state lives in `$state/policy/applied.toml`; edits made while the
     daemon was off are treated like live edits (loosening waits for a click).
   - A "no" or a timeout is `Decision.REFUSED` with `decided_by` `"user"` / `"timeout"`
     (as the `Decision` docstring says); a yes is `ASKED`. Allowed proactive reads have
     `decided_by="proactive"`. One yes for a list: `decided_by="user:list"`. A
     notification click: `"user:click"`.
   - Loosening returns at once with "Click Allow on the notification ..." and applies on
     the click (60 s); the CLI does not wait.
   - Writing inside `read_only_paths()` (the config dir, `$state/policy`) through a tool is
     `user_only`: only the harness writes its own config.
4. **`ScreenLocked` producer**: nobody posts `core.events.ScreenLocked` yet. Policy
   blocks everything but sound commands while locked, so somebody (desktop or setup)
   needs to watch `org.gnome.ScreenSaver.ActiveChanged` and post it, plus the state at
   start.
5. **Questions from Jarvis's own processes** (risk, core/foundation): a CLI request whose
   peer is `from_jarvis` gets its questions in that same terminal, which Jarvis controls.
   Suggest core uses `NoAskChannel` (every question = no) for requests whose
   `req.peer.from_jarvis` is true.
   **Done (core, wave 3):** a CLI request whose peer is `from_jarvis` gets `NoAskChannel`;
   voice, schedule and offer requests use `ctx.ask_channel(req)`.

## shell (K06)

- Bind `linux_jarvis.policy.apps.read_only_paths(paths)` read-only in the sandbox (the
  config dir and `$state/policy`).
  **Done (shell, wave 3):** the write box mounts every `read_only_paths` entry read-only
  (a missing `$state/policy` is created empty first) and the classifier treats writes there
  like writes to the config: sensitive, path in `details["touches"]`. The read box was
  already read-only everywhere.
- Undo payloads policy understands (`policy/undo.py`): `{"kind": "restore", "copy", "path"}`
  (or your `{"restore", "to"}`), `{"kind": "move", "from", "to"}`,
  `{"kind": "trash", "path"}`, `{"kind": "config", "key", "old"}`,
  `{"kind": "gsettings", "schema", "key", "old"}`. Copies must be inside `paths.undo_dir`
  (others are refused). No payload for sends: the log says "no undo".
- Keep passing `details["touches"]`: policy makes autostart files sensitive and Jarvis's
  own config user_only from it.
  **Done (shell, wave 3):** unchanged in `tools/run.py`; a write into `$state/policy`
  reaches the real engine as user_only (evidence wave2-shell.md, "Wave 3 follow-ups").

## desktop (K10/K11)

- `details={"private": win.private}` in look/act/open (see foundation 2).
- `ActResult.undo` with the payload kinds above when an act step moves or edits a file.

## memory (K07)

- `recipe` run: call `approve_list("Run <name>?", step_actions, req)` once at the start and
  pass `details={"approved": token}` on each step's action. Steps that send after external
  text still ask (plan 1105-1106).
- `forget`'s undo payload `{"memory_item": {...}}` is restored with
  `backends.memory.remember(body, kind=, about=, source="undo")`.

## capture (K21)

- End of meeting: `approve_list(title, actions, req, meeting=True)` with the Outline/Plane
  actions, then `details={"approved": token}` on each.

## integrations.mcp (K08)

- Per-server rules: `engine.extra_rules["mcp:<server>"] = (Rule(name, Effect.ASK|Effect.REFUSE, tool=..., category=...),)`
  (`linux_jarvis.policy.apps.Rule`, `linux_jarvis.policy.rules.Effect`). They only tighten.
- MCP tool output is text from someone else: set `req.external_text = True`.

## setup (K05) and tray (K19)

- `apps` command (implemented): `action="list"` -> `{"mode", "mode_until", "mode_before",
  "apps", "sites", "pending": [new app ids], "confirming": [titles waiting for a click],
  "problems"}`. `action="set"` accepts `apps`/`sites` dicts (`""`/`"pending"`/None = ask
  first) or one `name`/`permission`/`site`, and `first_run`. First run is applied without
  a click only while no app or site was ever set; later loosening waits for one click.
- The new-app notification (P4) is itself a click: call
  `engine.change_app(app, perm, clicked=True)` in-process (never from the socket).
- `engine.suggest = fn(app_id) -> AppPermission` gives auto mode its suggestion for a new
  app (default: on_request).
- The tray menu may call `engine.change_mode(mode, peer=None)`; loosening still shows the
  notification.

## core (K03) and watch (K22/K23)

- 30-day purge of `turns` (core) and `offers` (watch); policy purges `actions` only.
- `RequestStarted`, `OfferMade`/`OfferReplied` feed `jarvis log -f` (already subscribed).
- Proactive reads: `RequestContext(origin=Origin.OFFER, proactive=True)` (as AGENTS.md says).

## Fix pass (after review)

Foundation, please add to **deviations.md**:

- **Locked screen refuses instead of waiting.** Plan 1915-1916 / 1134-1135 say requests,
  reads and the look *wait* for the unlock. Policy refuses them (`decided_by="locked"`,
  reason "the screen is locked; only stop and sound commands work until the user unlocks
  it"), because holding a tool call open inside a Claude turn for an unknown time breaks
  the request time budget (plan 1587-1667). The waiting belongs where a request is born:
  see core/voice and watch below.
- **Sound commands while locked** are one simple command only: `wpctl`
  (set-volume, set-mute, get-volume, status), `pactl` (set-sink/source-volume/mute),
  `playerctl` (play, pause, play-pause, stop, next, previous, volume, status), `amixer`
  (set, sset, get, sget); no `; & | $ ( ) < > ` quotes or globs; category at most edit.
- **Mode and deadline are one value.** A later or removed deadline of a timed mode, or a
  looser mode to fall back to, is loosening (click; refused from Jarvis). Leaving a timed
  mode for a mode that is stricter now but looser after the deadline applies the stricter
  part at once (keeping the deadline) and waits for the click for the rest.
- **New app in auto mode** is announced once per app per daemon run; the app stays new
  (listed as waiting) and nothing is written to apps.toml (writing `on_request` for an app
  that has no entry would be a loosening without a click).
- **Cancelled countdown** is `Decision.REFUSED` with `decided_by="user:cancel"`; the log
  shows `asked <summary>    you: cancel`.

## core (K03) and voice (K15-K18): hold requests while the screen is locked

Policy refuses everything but stop and simple sound commands while `ScreenLocked(locked=True)`.
To match plan 1915-1916 ("Pedidos ... esperam você desbloquear"), a request born while
locked (voice or CLI) should wait for `ScreenLocked(locked=False)` before starting its
turn (cancellable with stop), instead of starting and getting refusals.
**Done (core, wave 3) for CLI requests:** see requests/voice.md item 8 (voice holds its own,
schedule holds its reminders).

## voice (K18)

`audio/commands.run_command` falls back to a `for p in $(busctl ...)` loop when playerctl
is missing. That line is not one simple command, so with the screen locked policy refuses
it. Either require playerctl (installer) or send one `busctl --user call ...` per player.

## shell (K06)

Policy now also sweeps `paths.undo_dir` at each 30-day purge (start, then every 6 h):
top-level entries whose later of mtime/ctime is older than 30 days are removed (folders
with `rmtree`, symlinks unlinked, never followed). Keep one folder (or file) per action at
the top of `undo_dir`, as `shell/effects.py` does now; do not sweep it yourself.

## Wave 3 follow-ups (policy)

### Foundation

6. **`is_browser(app)` in `integrations/browser/api.py`** (`address.is_browser` exists). Policy
   needs it to treat a browser window with an unknown address as `on_request`. Until then it
   calls `is_private_window(app, "private browsing")`, which is True exactly when the app is
   a browser (marked shortcut in `policy/engine.py`).
7. **`jarvis undo` should stream like `ask`** (`cli.py`: `stream("undo", ...)` instead of
   `call("undo")`, sending `tty`). Shell's undo steps go through the `run` tool, so a step
   that needs a yes (in balanced: `gio trash`, `gsettings set`) is asked in the terminal. Today
   `protocol.call` sends no `tty`, so policy uses `NoAskChannel` and such a step is refused:
   the undo stops there and says so.

### Capture

8. The strict xfail `test_one_yes_covers_the_save_turn_with_the_real_policy` needs
   `"approved": token` in the save-turn write's `details` (core stamps it through
   `tools.runtime.approving`). See capture.md, "To policy" item 2.
