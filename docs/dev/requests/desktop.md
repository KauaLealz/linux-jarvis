## From capture (K20, K21)

See docs/dev/requests/capture.md, section "To desktop": a structured Meet captions + mic button read.

## From integrations-browser-vault (K13, K14, K27)

See docs/dev/requests/integrations-browser-vault.md: section B (the login step, items 1-8;
new: **B8**, build the login action with `site=candidate.site`, and the re-check of B2),
section F (**E2/E4**: `fields_from_link` in `tools/open.py`, `email_fields`/`event_fields`
for Gmail Send and Calendar Save in `plan_act`), and A4 (the `password` act step for S2).
`BrowserBackend.current_url` now returns the tab's document URL with its scheme, or None
when the address bar disagrees with the loaded page.

# Requests from desktop (K10, K11, K12)

The desktop backend is registered in slot `desktop` by `desktop/service.py`. Until each
request below is applied, the code works around it locally (noted per item).

## Foundation (contracts)

1. **`ToolResult.to_text` for failures should keep `text`.** Plan 1800: "act stops at the
   first failing step and returns the new list if the window changed". `fail()` has no
   body and `to_text()` drops `text` when `ok` is false, so `tools/act.py` can only say
   "The window changed: look again". Proposal: `fail(reason, next="", *, text="")` and,
   in `to_text()`, append `text` after the `next:` line when set. Until then
   `tools/act.py` puts the new list (through `long_text`) at the end of the reason,
   marked `shortcut:`.
   **Done (desktop, wave 3):** `tools/act.py` returns `fail(reason, next, text=new_list)`;
   the shortcut is gone (`test_a_failed_step_after_the_window_changed_returns_the_new_list`).
2. **`PolicyEngine` grows the apps API** in `policy/types.py`, so the new-app answer has a
   typed path:
   ```python
   def app_permission(self, app: str) -> AppPermission | None: ...      # None = new app
   async def change_app(self, name: str, permission: AppPermission | None, *, site: bool = False,
                        peer: PeerInfo | None = None, clicked: bool = False) -> dict[str, Any]: ...
   ```
   (the policy `Engine` already has `change_app` and `state.apps`). `StubPolicy`:
   `app_permission` reads nothing (None), `change_app` raises `not_built`. Today
   `desktop/apps.py` duck-types `engine.change_app(..., clicked=True)` and
   `engine.state.apps`, and with the stub it writes the one `[apps]` key itself
   (tomlkit, comments kept) — marked `shortcut:`.
   **Done (policy, wave 3), the policy part:** the real `Engine` implements
   `PolicyQueries.app_permission(app, site=None)` (None = new app, no side effects) and
   `PolicyControls.change_app`; check with `isinstance`.
   **Done (desktop, wave 3), the desktop part:** `desktop/apps.py` reads through
   `PolicyQueries.app_permission` and answers through `PolicyControls.change_app(...,
   clicked=True)`, both by `isinstance`; it reads and writes `apps.toml` itself only when
   policy is not running (the stub is neither). No duck typing left.
3. **`OpenTarget.args: tuple[str, ...] = ()`** (optional). The settings panel and the
   viewer's argv live in a cache inside the backend, keyed by the `OpenTarget` that
   `resolve_open` returned. Works, but a second process could not replay an open.
   **Done (desktop, wave 3):** `resolve_open` fills `OpenTarget.args`; `open` rebuilds the
   launch from the target alone (`launch.spec_of`); the backend cache is gone.
5. **New: re-export `app_id_from_unit` from `desktop/api.py`** (capture "To desktop" 3).
   `desktop/appid.py` is gi-free and imports only `brand`:
   ```python
   from linux_jarvis.desktop.appid import app_id_from_unit  # noqa: F401 - one app id for everyone
   ```
   Then capture (`audio/capture/pulse.py app_from_cgroup`) and policy can name an app the
   same way. It covers `app-<launcher>-<id>-<n>.scope`, `app-<id>@<n>.service`,
   `jarvis-app-<id>-<hex>.scope` and `snap.<snap>.<app>[-<uuid>].scope|service` ->
   `<snap>_<app>`; it takes one cgroup path (the last line of `/proc/<pid>/cgroup`).
6. **New (optional): re-export `email_fields`, `event_fields` from
   `integrations/browser/api.py`.** Desktop may not import `browser.links`, so `plan_act`
   hands what it read from a Gmail compose box or a Calendar form to `tools/act.py` under
   `email.*`/`event.*` keys of `ActPlan.fields`, and the tool builds the question fields.
   With the re-export, `plan_act` would build them itself and the keys would go away.
4. **deviations.md entries** (I cannot edit it):
   - A read prints at most **120 lines**; the rest is "... N more. Use find to filter."
     The plan gives the format but no number (chosen to stay near 900 tokens, plan 2298).
   - `act` categories not spelled out in the plan: `scroll`/`wait` = read; `at` (click
     by position) = send_change (nothing tells what is under the point); any click or
     key in GNOME Settings = send_change ("mudar configurações"); `Salvar`/`Save` = edit.
   - Chrome/Chromium/Electron wake-up is **only** `--force-renderer-accessibility` at
     launch (the plan's "read request" did not reproduce). An already running Chrome
     stays unreadable; `open` and `jarvis doctor` say so.
   - Chrome's page fields have **no EditableText** (verified, Chrome in headless GNOME):
     `fill` there always needs focus + paste, i.e. the clipboard and the portal keyboard.
   - Images need **Window Calls** (frame geometry to crop and to find overlapping windows).
     Without it `look(image=true)` is refused with the fix.
   - Without a reachable user systemd (manual runs, the isolated test session) `open`
     launches the app directly instead of `systemd-run --user --scope`.
   - libatspi **aborts the process** (`dbind-ERROR`) when the accessibility bus is not
     reachable. `desktop/service.py` checks `org.a11y.Bus.GetAddress` and connects to the
     socket first; if that fails the subsystem fails to start (daemon keeps running).
   - The clipboard save/restore is text only (wl-clipboard). Images or files on the
     clipboard are not restored after a paste.
   - The display scale is assumed to be 1 when cropping and when mapping `at` positions.
   - `act` needs a `look` (or `open`) of the window first; without a numbered list it
     fails before policy. It runs on exactly the list `plan_act` classified, so a read in
     between (a question left open) cannot swap the element the user approved.
   - `keys` (plan 1997-1999, 1912-1914): GNOME Shell shortcuts are refused (any `super`,
     any `ctrl+alt+…`, `alt+F1…F12`, `alt+tab/esc/space/grave`, `Print`); `shift+<char>`
     counts as text; a step may hold one single-key shortcut (Gmail's `c`) and nothing
     else, and only when a non-text element reports the focus. Each keys step re-reads the
     window and is refused if the focused element makes it stricter than what was allowed
     (Enter or space on `Pagar` = user_only; Delete outside a text field = send_change;
     anything in a password, card or code field = user_only).
   - Portal mouse and keyboard only go to the window in front: checked before every click
     and shortcut. Without Window Calls the window cannot be raised, so the user must bring
     it to the front.
   - Terminal panes inside other apps: elements with the terminal role, or named
     "terminal" (themselves or an ancestor), are never clicked, filled or typed into.
     Known false positive: a menu item "Open in Terminal" is refused too.
   - `scroll` of a container (moves the real pointer) = edit; scroll into view = read.
   - `open` follows only `http`, `https` and `mailto` links; other schemes (`vscode://`,
     `apt://`, `steam://`, `tel:`…) are refused (they make another app act).
   - No `apps.toml` (first analysis left for later) = every app is new: desktop asks at
     each app's first window (plan 305).
   - (wave 3) `{"password": ...}`: one per `act` call; `copy` and `save` go alone, never
     touch the window and need no `look` first; `generate` fills every password field
     except one named current/old ("Senha atual"), and fails before the vault saves
     anything when the list has no password field.
   - (wave 3) E2/E4 questions: recipients, subject and text (Gmail Send) and title, date,
     time and guests (Calendar Save) are read from the accessibility list by pt/en names;
     not checked on the live sites. Unreadable values give a "Check on screen" line.
   - (wave 3) `ScreenError`: a dialog that is a window of its own (GTK 4, zenity) is found
     by the 2 s window poll, because it sends no `showing` event (measured headless); an
     alert inside a window comes from Atspi `object:state-changed:showing`. Private, new
     and blocked apps are skipped; the text goes through the secret filter, and is empty
     while the filter is not running.
   - (wave 3) `UserTyped`: Atspi `text-changed:insert` on a FOCUSED and EDITABLE element,
     at most twice a second; text changes during `act` and for 1 s after are not the user's.
   - (wave 3) `FullscreenChanged` needs Window Calls (its `fullscreen` field); without it
     nothing is posted. `ActiveWindowChanged.site` is read when the active window changes,
     not when the tab changes inside it, and is None for blocked, new and private windows.
   - (wave 3) `InputInUse(active=True)` while the RemoteDesktop portal session is open
     (portal mouse and keyboard only; element actions and direct text are not "input").

## Policy (K04)

1. Done on my side: the new-app answer calls `change_app(app, perm, clicked=True)` (the
   notification is the click); since wave 3 through `PolicyControls`, and reads through
   `PolicyQueries.app_permission` (foundation 2).
2. Done: `details={"private": win.private}` in `look` and `act`.
3. **"Waiting" row** (status, plan 507): desktop posts `AppWindowOpened(is_new=True)` when
   a new app's window appears and keeps its own list (`windows.pending`, also in its
   status summary). Policy can count those events and drop an app on `change_app`.
   **Done (policy, wave 3):** the "waiting" row counts each `AppWindowOpened(is_new=True)`
   whose app is not in apps.toml and drops it on `change_app` (any answer, clicked or
   not). A proactive read no longer adds an app to that row. Test:
   `tests/unit/policy/test_service.py::test_waiting_row_counts_new_app_windows_until_the_answer`.
4. **Auto mode and new apps** (plan 345: "segue a própria sugestão e avisa"): desktop asks
   in every mode. If auto mode should skip the question, expose
   `engine.state.mode` + `engine.suggest(app)` in the contract and desktop will apply the
   suggestion with `change_app(..., clicked=False)` and a `Say`.
5. Undo for `act` (`ActResult.undo`): not produced yet. A fill could carry
   `{"kind": "fill", "window": id, "field": n, "old": text}`, but policy's undo cannot
   call desktop (acting module). Needs an undo hook through `tools.call("act", ...)`.

## Integrations browser/vault (K13, K14)

Your section B, item by item:

1. Done: a login step answers exactly `login filled`; the user name field's value is also
   hidden in the `changed:` line and the returned list.
2. Done in `tools/act.py`: the tab address is checked again right before
   `vault.credentials()`; a different host fails with "the page changed before the login
   was filled".
3. Done: `set_text_contents` (then delete + `insert_text` with the UTF-8 byte length);
   never the clipboard, never keys. Note: Chrome's page fields have no EditableText at all
   (see foundation 4), so a login in Chrome fails with "the password field did not accept
   the text; ask the user to sign in themselves" until there is a safe way to type there.
4. Done: first SHOWING password field; the user name is the nearest editable field before
   it (40 elements back at most). Attributes (`autocomplete`) are not read yet.
5. Done: every `look`, `open` and `act` text goes through `backends.secrets.redact`
   (fails closed while the vault is not built) and password values are never fetched.
6. Done (wave 3): `backend._image` calls `vault.api.image_must_be_refused(elements)` (the
   pure function, no slot) for the window and for any window on top of it, with objects
   carrying `role`, `showing` and `attributes` (empty: not fetched). Desktop's own check
   stays.
7. Done (wave 3): `WindowInfo.private = is_private_window(f"{id} {label}", title,
   frame_name)` from `browser/api.py`; desktop's own regex is gone.
8. Done (wave 3), B8: the login and `password` actions use `site=candidate.site` (or the
   save target's host), the same read that chose the item.

## Setup (K05) / doctor

- FYI (fix pass): with no `apps.toml` desktop now treats every app as new and asks at its
  first window, as your "later" text promises (plan 305). On a fresh install the daemon
  starts before the first-analysis screen is answered, so one urgent notification per
  open app can appear behind that screen. If that is unwanted, tell desktop how to know
  the first-analysis screen is open (an event or a file), and it will hold the questions
  (reads stay refused meanwhile).

- Done (your "doctor checks already covered by setup"): desktop's doctor no longer checks
  toolkit-accessibility or Window Calls. It checks live behaviour only: the accessibility
  tree answers (with the window count), the RemoteDesktop portal (and whether a restore
  token is saved), and running Chromium/Electron apps that show under 3 elements.

## Watch (K22)

- Desktop already polls the window list every 2 s and posts `AppWindowOpened` and
  `ActiveWindowChanged`. Watch can subscribe instead of polling again.
- Screen lock (`org.gnome.ScreenSaver.ActiveChanged` -> `ScreenLocked`), asked for in
  policy's file: not built by desktop; it fits watch or setup.

## Answers to requests addressed to desktop

- capture 1 (`captions(window)`) and 2 (find a window by app): **not done this wave**.
  `window(ref)` matches the app id and the title, so `window("Meet")` works; check
  `info.app` as you do. The look-text parsing fallback stays valid.
- watch, never post private windows: **done**. `AppWindowOpened` and
  `ActiveWindowChanged` carry an empty title when the window is private (unit test
  `test_watcher_never_posts_a_private_window_title`).
- watch, first line `window: <app> | <title>`: already the header of every read.
- watch, screen errors, fullscreen, user typing, and setup's InputInUse event: **done
  (wave 3)**; see watch.md and setup.md ("Done (desktop, wave 3)").
- memory 12 (user actions inside a window): **not done**; needs a new event type too.
- core 12 (`site` on `ActiveWindowChanged`): **done (wave 3)**, when the browser backend
  knows the tab's address (None otherwise, and for blocked, new and private windows).
- capture 3 (one app id): **done (wave 3)** in `desktop/appid.py`; re-export asked above
  (foundation 5).
