# Requests from watch (K22, K23), wave 2

Watch works around each item locally today; the integration wave can apply them.

## To foundation

1. **Done (wave 3).** **`core/events.py`: move four event types from `watch/events.py`.** Same names and fields:
   - `UserTyped(Event)`: no fields; the moment the user typed (A4 gate: 3 s without typing).
   - `FullscreenChanged(Event)`: `fullscreen: bool`, `app: str = ""`.
   - `WatchFor(Event)`: `kind: Literal["download"]`, `note: str = ""`, `turn_id: int | None = None`,
     `expires_in: float = 21600.0`. L2, see "To core".
   - `LookChanged(Event)`: `looking: bool`. The tray shows when Jarvis looks (A5).
   After the move, watch imports them from `core.events` and deletes its copies.
   Wave 3: watch imports all four from `core.events`; its copies are gone. `watch/events.py`
   still re-exports `LookChanged` (the same class) only because `tray/service.py` and
   `tests/unit/setup/test_tray.py` import it from there; see "To tray (setup)".
2. **Done (wave 3).** **`core/events.py`: `ScreenError` gets `window_id: str = ""`** (the desktop window id,
   which `look(window=...)` resolves exactly). Today watch reads by title part, and a part
   such as "Error" may resolve to another window; watch then drops the trigger text
   (`look.same_app`). With the id, watch reads that window and the check goes away.
   Wave 3: the look reads `look(window=<window_id>)`; `same_app` is gone. A `ScreenError`
   without `window_id` is dropped (logged), so desktop must always fill it.
3. **Done (wave 3).** **`core/events.py`: `TerminalStateChanged` gets `command: str = ""`** (the command that
   just finished). Watch would then count "the same failed command in the same terminal"
   once a day, as plan 2272 says; today it waits 10 min between failures of one terminal.
   Wave 3: with `command`, the key is (terminal, command, digits and spacing ignored), once
   a day. Only an event with an empty `command` still uses the 10-minute wait, so the
   deviation "triggers again after 10 min" (item 5) now applies only then.
   **Shell (wave 3):** `command` is filled when a terminal goes from running/asking to
   idle/exited: the line Jarvis typed (if a program started within 5 s of typing it), else
   the foreground program's name (`make`, `sleep`; what the user typed is not known). Note:
   `exit_code` is only known when the pane dies (`exited`); a command that fails at a live
   shell prompt gives `idle` with `exit_code=None` (tmux 3.6 does not report it).
4. **Done (wave 3).** **`tools/backends.py`: annotate `brain: BrainBackend` and `mcp: McpBackend`** (also asked by
   core and schedule). Wave 3: watch reads `ctx.backends.brain`; `_brain()` is gone.
5. **`docs/dev/deviations.md`**, please add:
   - Every trigger (failed command in a Jarvis terminal, error word in an allowed app's
     notification, window title or Claude Code hook) skips the 1-minute wait, but only an
     error on screen also skips the 10-minute offer limit (plan 2296). "Error on screen" is a
     `ScreenError` event or a new `alert`/`dialog` line with an error word in the window the
     look just read. A trigger counts once per day, and only after a look with it ran.
   - A failed command in a Jarvis terminal triggers again after 10 min (the event does not
     name the command; see item 3).
   - Change detection counts characters really added (line diff, then a character diff in
     changed lines): typing one character is 1, not the whole line.
   - The proactive look does not run while the screen lock state is unknown (before
     `org.gnome.ScreenSaver` answers, or when it is missing; doctor shows it).
   - Change detection keeps one baseline per window (the first line of the `look` result),
     the last 20 windows, instead of only "the previous look". Switching between two windows
     does not cost a Claude call each time.
   - An unanswered offer becomes `ignored` after 10 minutes or when the next offer is shown.
     "Agora não" twice, or "Não sugerir isso" once, ends that kind. A kind is
     `<error|tip>:<app>`, so refusing tips in one app does not silence errors elsewhere.
   - The look summary starts with `user's language: pt|en`, because the watch prompt asks for
     "the user's language" and a summary in English made Haiku answer in English.
   - The `watch` socket command also takes `{"for": "download", "note": "..."}` (L2).
   - Intervals from 10 s to 1 h are accepted (`jarvis watch 2s` is refused with the fix).

## To core

- **L2 "me avisa quando o download acabar".** Post `WatchFor(kind="download", note="...",
  turn_id=...)` on the bus (or send the socket command `watch` with `{"for": "download"}`).
  Watch shows one quiet notification ("Download concluído / relatorio.pdf está pronto.", or
  `note` when given) at the next `DownloadDone`, then forgets it; it expires after 6 h.
  No Claude call and no look. The socket command refuses (`watch_downloads_off`, what + fix)
  when the Downloads folder is not watched; the bus event cannot answer, so prefer the command. A tool path: the `schedule` tool could map "when the download
  finishes" to this event; that is schedule's or core's call.
  **Not done (core, wave 3):** core has no tool for it and Claude cannot post bus events; the
  path is a tool (schedule's `schedule` tool or a new one), which needs a contract change.
- **Accepted offers** call `brain.submit(offer_text, origin=Origin.OFFER,
  accepted_offer=offer_text, extra_context=<the look summary>)`. The summary holds screen
  text written by others: please turn `external_text` on for that turn.
  **Done (core, wave 3):** every `submit` with `accepted_offer` runs with the external-text
  mark on (also capture's save turn: a transcript is someone else's text); it stays on for the
  conversation (`test_accepted_offer_turn_has_the_external_text_mark`).
- **Quota.** Watch reads `brain.quota()` every second and `QuotaUpdate` events: at >= 80 % it
  looks every 5 min, at >= 95 % it stops and says when it returns (from `resets_at`). Please
  post `QuotaUpdate` whenever the meter changes.
- **`oneshot(kind="look", model="quick")`** must open a new session without tools and close it
  (plan 2289-2290). Measured with the real prompt and Haiku through `claude -p`:
  boring screen -> `<quiet/>`; a traceback -> two sentences on one line (watch keeps the first
  line, at most 280 characters).

## To desktop

- **Wave 3:** always fill `ScreenError.window_id`. Watch drops a `ScreenError` without it.

- **`ScreenError.app` must be the same desktop id as in `ActiveWindowChanged`** (for example
  `org.gnome.TextEditor`): watch gates it with the app's permission before anything else.

- **Post `ActiveWindowChanged` and `AppWindowOpened` from the 2 s window poll** (plan 2263).
  Watch builds the window timeline from them. Never post them for private windows, or post
  them with an empty title (watch also drops titles that look private).
- **Post `ScreenError(app, title, text)` for Atspi alert and dialog events** (role alert,
  dialog, notification; `object:state-changed:showing`). `title` must be a title part that
  `look(window=...)` resolves. Watch reads that window through the look tool before saying
  anything, so blocked apps stay out.
- **Post `FullscreenChanged`** when the active window enters or leaves full screen (Window
  Calls gives the window state).
- **Keep the first line of a `look` result as `window: <app> | <title>`**: watch uses it as the
  window key and the app name in the summary.
- **Typing.** Watch has its own Atspi listener (`object:text-changed:insert` on a FOCUSED and
  EDITABLE element, timestamp only). If desktop already listens to these events, post
  `UserTyped` instead and watch will drop its listener.

**Done (desktop, wave 3):**
- `ScreenError(app, title, text, window_id)` always carries the window id and the same app
  id as `ActiveWindowChanged`. Sources: alerts and dialogs that show inside a window (Atspi
  `object:state-changed:showing`, roles alert/dialog/notification) and dialogs that are
  windows of their own, found by the 2 s poll (GTK 4 dialogs send no showing event,
  measured headless with zenity). Private, new and blocked apps are never posted; the text
  (alert name and labels, at most 300 characters) goes through the secret filter and is
  empty while the filter is not running. The same text in the same window counts once in
  10 s. Proven headless: `ScreenError(app='org.gnome.Zenity', title='Sync',
  window_id='a<pid>.0', text='Sync Erro: disco cheio (<secret>) OK')`, and `look(window=id)`
  read that dialog.
- `FullscreenChanged(fullscreen, app)` from the 2 s poll when the active window's Window
  Calls `fullscreen` value changes (also when the focus moves to a window in another state).
  Nothing without Window Calls.
- `ActiveWindowChanged.site`: the tab's host, read when the active window changes; None for
  other apps and for blocked, new and private windows. Gate it with
  `app_permission(app, site)` before using it.
- `UserTyped()` from desktop's own Atspi listener (`text-changed:insert` on a FOCUSED and
  EDITABLE element, at most twice a second); text that `act` writes (during the call and
  1 s after) does not count. Watch can drop its `TypingListener`; until then both post.

## To policy

- **Proactive reads.** `authorize(Action("look", READ, proactive=True), RequestContext(origin=
  OFFER, proactive=True))` must allow only apps marked `allowed`, refuse `on_request` and
  `blocked`, never ask (no new-app question from the watcher) and not count as "refused" in the
  status footer. Watch calls it per look and, through `AppGate`, once a minute per app for
  window titles, notifications and calls.
- **Done on the watch side (wave 3).** **A cheap lookup `app_permission(app: str) -> AppPermission | None`** (sync, no side effects,
  None = new app; the same method core and desktop asked for). `AppGate` already calls it
  when the engine has it. Until then it falls back to a proactive `authorize()`, which makes
  every notification sender and window app show up as a pending "new app" (reviewer
  finding). Please add it, or make proactive `authorize()` stop recording new apps.
  Wave 3: `AppGate` now checks `isinstance(policy, PolicyQueries)` and calls
  `policy.app_permission(app)`; the `authorize()` fallback is gone. Until the real engine
  implements `PolicyQueries`, the gate answers "no" for every app: watch notices no window
  titles, notifications or calls (the look itself still goes through `authorize()`).
  **Done (policy, wave 3):** `Engine` implements `PolicyQueries.app_permission`, and a
  proactive `authorize()` no longer records a new app either.
- **The mode.** If a mode should turn the proactive look off, refuse proactive reads in it;
  watch has no mode logic of its own.

## To voice

- **"Jarvis, pode" / "quero"** -> post `OfferReplied(offer_id=0, reply="yes")`; 0 means the
  latest open offer. "Agora não" -> `reply="not_now"`, "não sugere isso" -> `reply="never"`.
  `OfferMade` carries the id when voice wants to track it.
- **"Para de olhar" / "olha a cada 5 minutos"** -> post `WatchIntervalChanged(seconds=None|300)`;
  watch applies it at once and saves `watch.interval`.
- Watch reads `voice.quiet_hours` from config at start; post a config change event (or tell
  watch) if quiet hours can change at run time.

## To tray (setup)

- **Wave 3:** `LookChanged` now lives in `core/events.py`. Please import it from there in
  `tray/service.py` and `tests/unit/setup/test_tray.py`; watch then drops its re-export.

- `LookChanged(looking=bool)` marks a look in flight (icon, A5). `OfferMade`/`OfferReplied` give
  the offers. The tray's "stop looking" posts `WatchIntervalChanged(seconds=None)`.

## To schedule

- Watch now posts `ScreenLocked(locked=...)` from `org.gnome.ScreenSaver` (`GetActive` at
  start, then `ActiveChanged`), answering schedule's request. Desktop should not post it too.

## To memory

- A refused kind is stored with `remember(text, kind="correction", about="watch",
  source="watch")`. The text is a fixed sentence written by watch ("Proactive look: the user
  does not want tips offered about <app>."), never the offer text. Please accept
  `source="watch"` and never expire watch corrections.
  **Done (memory, wave 3):** accepted; memory items never expire, and a watch correction
  no longer replaces another one about a different app (`memory/store.py`).

## Dependencies

None new: `dbus-fast`, `watchfiles` and `desktop-notifier` are already pinned.
