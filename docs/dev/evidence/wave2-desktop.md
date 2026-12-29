# Wave 2 evidence: desktop (K10, K11, K12)

Run on 2026-12-28, Ubuntu 26.04, GNOME 50 Wayland, Python 3.14.4. Labels: **PROVEN** (seen in
a real channel), **CHECKED** (unit test or fake only), **NOT DONE** (with the reason).

Nothing here touched the user's desktop. Real interaction ran in the isolated headless GNOME
of `docs/dev/libraries-desktop-audio.md` (`gnome-shell --headless`, `WAYLAND_DISPLAY=jarvis-test-0`,
private session bus **and** an empty private system bus, XDG dirs under `/tmp/desktop-lab/home`,
`GSETTINGS_BACKEND=memory`). No real mouse or keyboard, no gsettings/dconf change, no
extension, no microphone or speaker, no Claude call (0 used).

## Gate

```
$ uv run ruff check src/linux_jarvis/desktop src/linux_jarvis/tools/{act,look,open}.py tests/unit/desktop tests/desktop -> All checks passed!
$ uv run ruff format --check (same paths)                                  -> 27 files already formatted
$ uv run pyright (same paths)                                              -> 0 errors, 0 warnings, 0 informations
$ uv run pytest -q tests/unit/desktop                                      -> 55 passed
$ uv run pytest -q tests/unit/desktop tests/test_import_boundaries.py tests/contract tests/unit/test_tools.py -> 118 passed
$ uv run pytest -q tests/desktop                (outside the isolated session) -> 6 skipped
$ /tmp/desktop-lab/run.sh .venv/bin/python -m pytest -m desktop tests/desktop -s -v -> 6 passed in 15.7 s
```

## Fix pass (review findings)

Same rules: isolated headless GNOME only, no Claude call. Gate after the fixes:

```
$ uv run ruff check / ruff format --check / pyright (desktop paths, tools/{act,look,open}.py, tests) -> clean, 30 files formatted, 0 errors
$ uv run pytest -q tests/unit/desktop tests/test_import_boundaries.py tests/contract tests/unit/test_tools.py -> 147 passed
$ /tmp/desktop-lab/run.sh .venv/bin/python -m pytest -m desktop tests/desktop -s -v      -> 7 passed in 16.5 s
```

| # | Finding | State | Evidence |
|---|---|---|---|
| 1 | act could click a user_only element after a milder approval (two listings) | fixed, PROVEN (part) | `plan_act` fails with no list ("this window has no numbered list yet / Call look on it first") and pins the exact list it classified; `act` runs on that list only. Headless GTK 4 shop: act before look refused; click "Pagar agora" reached policy as `user_only`. Read-between-plan-and-act: unit `test_act_runs_on_the_list_policy_approved_even_after_a_new_read`. Proactive looks no longer replace Claude's numbers (`test_proactive_reads_keep_claudes_numbers`) |
| 2 | keys could type text, press a focused Pagar, reach shell shortcuts | fixed, PROVEN (part) | headless Text Editor: `c` refused ("no element of the window reports the focus, so “c” could type text"), `alt+F2` refused ("GNOME Shell shortcut"), `hello` refused. Categories by the receiving element and the live re-check: unit tests (`test_keys_take_the_category…`, `test_keys_are_checked_again_against_the_focus…`, `test_gnome_shell_shortcuts_are_refused`). Moving the focus headless is not possible (grab_focus returns False in an inactive window) |
| 3 | empty-title frame of another app matched | fixed, CHECKED | `_match_frame` only accepts title matches among frames of the same app id and skips empty titles; `test_a_window_never_gets_another_apps_frame` (the reviewer's gnucash case returns None -> `no_tree`). Window Calls is not in the headless session |
| 4 | portal input went to whatever window had the focus | fixed, CHECKED | every portal click/shortcut first checks the window is in front (Window Calls focus, else the Atspi ACTIVE frame); `test_portal_input_only_goes_to_the_window_in_front` (a terminal took the focus: refused, no portal call). No RemoteDesktop portal headless |
| 5 | P4 gate relied on the 2 s poll | fixed, PROVEN | `gate()` checks apps.toml on every tool call and asks. Headless run: `look` before the answer refused, asked once. Race unit: `test_a_new_window_is_held_before_the_poll_sees_it` |
| 6 | no apps.toml = never asked | fixed, CHECKED | `test_first_analysis_left_for_later_asks_each_app`; note to setup in requests |
| 7 | open dispatched any URI scheme | fixed, CHECKED | only http, https, mailto; `test_open_follows_only_web_and_mailto_links` (vscode, steam, apt, tg, tel; also with app=firefox) |
| 8 | terminal panes inside other apps | fixed, CHECKED | role terminal or "terminal" in the element or an ancestor name: click/fill/keys refused; `test_terminal_panes_inside_other_apps_are_refused`. Not tried on a real VS Code (not installed) |
| 9 | scroll = read could move the pointer for the proactive look | fixed, CHECKED | `act` refuses proactive requests in the tool; scroll of a container = edit (`test_scroll_with_the_mouse_is_not_a_read`) |
| 10 | failed step dropped the new list | fixed (shortcut), PROVEN | the new list is appended to the reason until foundation request 1. Headless Text Editor (`/tmp/desktop-lab/headless-run3b.txt`): `reason: step 0 failed: mouse and keyboard are not available … The window changed; its new list: window: Text Editor | …` |

Found by the real run: `atspi.focus` raised `GLib.Error` ("atspi_error (1)") on GTK 4 text
views, which crashed a fill; it now returns False (fill no longer depends on it).

## Requirements

| Code | State | Evidence |
|---|---|---|
| C2 open app, site, file, folder, settings; wait for the window and say what is in it | PROVEN (apps) / CHECKED (rest) | headless: `open` Calculator and Text Editor waited for the window and returned the numbered list (below). Resolution of site, file, folder and settings panel: unit tests on this machine's `.desktop` files. The `systemd-run --user --scope` path: CHECKED (no user systemd in the isolated session, so the direct launch ran, marked shortcut) |
| C3 read, click, fill and check: GNOME apps | PROVEN | Calculator `7 + 2 =` by element actions, display `value="9"` checked, 0.53 s with the change wait (0.57 s in the fix pass). Text Editor fill `Olá, ação: ç Ç € ^~ «aspas» — fim` read back equal, 0.17 s |
| C3 Chrome | PROVEN (read, click) / CHECKED (fill) | Chrome launched with `--force-renderer-accessibility`: page read, checkbox + "Salvar" clicked, title changed to "Salvo:". Chrome page fields have no EditableText, so fill needs paste: without clipboard/portal it fails with a clear reason (proven); the paste path is unit-tested only |
| C3 Firefox, LibreOffice, VS Code, Slack | NOT DONE | not installed in the isolated session / not run this wave |
| C4 click by position on an image | CHECKED | `at` step and crop in unit tests (real PNG cropped with GdkPixbuf). The headless session has no RemoteDesktop or Screenshot portal, so no real click by position |
| K11 portal (mouse, keyboard, shortcuts) | CHECKED | portal session, key parsing, click/drag/scroll with fakes; focus check before each portal input (unit). Proven headless: keys without a portal fail with the fix; text passed as keys, single keys with no known focus and GNOME Shell shortcuts are refused |
| K11 window image refusals | PROVEN (no Window Calls) / CHECKED (rest) | headless: `look(image=true)` without Window Calls refused with the fix. Password field, private, blocked or pending overlapping window: unit tests |
| Password values never read (S3) | PROVEN | GTK4 PasswordEntry shows `value=<hidden>`; the value is never fetched; the vault filter ran (fake) |
| Terminals refuse act | PROVEN | Ptyxis: "act does not click or type in terminals / Use run or terminal for commands." |
| P4 ask once about each new app, read nothing before the answer | PROVEN (minus the click) | headless: `AppWindowOpened(is_new=True)` for Text Editor only; `look` before the answer refused ("Text Editor is a new app ..."); answer written as `"org.gnome.TextEditor" = "on_request"`; a second window did not ask again (`asked: ['org.gnome.TextEditor']`). Urgent notification sent in pt and en on the isolated notification server (buttons Liberar / Só quando eu pedir / Bloquear); the click itself cannot happen headless, so the answer came from a fake asker |
| K12 site permission | CHECKED | `act`/`look` pass `site` (from the browser slot) in the Action; policy decides. Covered by `tests/unit/test_tools.py` |
| Private windows never leak a title in events | CHECKED | `test_watcher_never_posts_a_private_window_title` |
| Daemon with desktop only | PROVEN | `JARVIS_SUBSYSTEMS=desktop` in the isolated session: `jarvis` -> "● On.", `jarvis status`, `jarvis doctor` (below), `jarvis quit` -> "Jarvis is off." |
| Live session app count (read only) | NOT DONE | the accessibility bus is not reachable from this agent's sandbox; libatspi would abort, so the service now checks the bus first and fails to start with a clear reason |

## Measurements (headless)

- Calculator read: median 127 ms, max 158 ms. Text Editor read: median 104 ms, max 136 ms.
  Fix pass: Calculator median 143 ms, max 185 ms; Text Editor median 86 ms, max 94 ms.
- act Calculator 4 clicks + wait: 0.53 s. Text Editor fill + check: 0.17 s. Chrome 2 clicks: 0.17 s.

## Samples

```
--- act 7 + 2 = (0.53 s with the change wait) ->
[0] ok: clicked [30] “7” (click)
[1] ok: clicked [68] “+” (click)
[2] ok: clicked [44] “2” (click)
[3] ok: clicked [76] “=” (click)
changed: [20] field "" value="9"; [91] button "Desfazer"; 1 new: [14] text "7+2"

--- look at a sign-in window ->
[2] field "" value="ana"
[3] field "" value=<hidden>

--- look before the answer ->
reason: Text Editor is a new app and the user has not answered whether Jarvis may use it
next: Tell the user to answer the notification (or run jarvis apps), then try again.

$ jarvis doctor
  ✓ Accessibility tree
  ✗ Mouse and keyboard (remote desktop portal)
      Not available: only elements with their own actions can be used.
      Install xdg-desktop-portal-gnome; the first use asks you once.
  ✓ Chrome and Electron apps
```

The accessibility setting and Window Calls lines moved to setup's doctor (setup's request).

## Shortcuts and known limits

- Display scale assumed 1 when cropping and mapping `at` positions.
- Clipboard save/restore is text only (wl-clipboard).
- Without a reachable user systemd, `open` launches directly instead of a scope.
- New-app answer falls back to a tomlkit write of `apps.toml` when the policy engine lacks
  `change_app` (stub).
- Requests to other owners: `docs/dev/requests/desktop.md`.

## Wave 3 follow-ups

Run on 2026-12-28. Same rules: real interaction only in the isolated headless GNOME (recipe
above, own `LAB_HOME=/tmp/desktop-lab-w3/home`, empty private system bus), no real input,
no gsettings, no extension, no microphone or speaker, no Claude call (0 used).
`rbw`, `tmux`, `parec`, `gitleaks` and `espeak-ng` are not installed (`command -v`), so
the real vault is not used: S2 ran against a stand-in `RbwVault`.

Gate:

```
$ uv run ruff check / ruff format --check / pyright  (src/linux_jarvis/desktop, tools/{act,open,look}.py,
  tests/unit/desktop, tests/desktop)                                -> All checks passed! / 33 files already formatted / 0 errors
$ uv run pytest -q tests/unit/desktop                                -> 110 passed
$ uv run pytest -q tests/unit/desktop tests/test_import_boundaries.py tests/contract tests/unit/test_tools.py -> 176 passed
$ uv run pytest -q -m "not desktop and not audio"  (whole suite)     -> 1138 passed, 1 xfailed (capture O6)
$ /tmp/desktop-lab/run.sh .venv/bin/python -m pytest -m desktop tests/desktop -s -v  (LAB_HOME=/tmp/desktop-lab-w3/home)
                                                                     -> 9 passed in 17.7 s
```

| Item | State | Evidence |
|---|---|---|
| A4 / K27 `{"password": "copy\|generate\|save"}` | generate PROVEN (stand-in vault); copy, save CHECKED; real rbw BLOCKED (needs: `sudo apt install rbw`) | headless GTK 4 sign-up form, below: the app's own check says both password entries hold the same 14-character password, the answer and the question never show it, credentials wiped. Copy (LOGIN, Site/Login, no look needed, window untouched), save (SEND_CHANGE, "Saves as"), shapes (one per call, copy/save alone, no login with it), "the vault is not running", page changed before the step, generate without a password field refused before the vault: `tests/unit/desktop/test_followups.py` |
| foundation 1: `fail(..., text=new_list)` | CHECKED | `test_a_failed_step_after_the_window_changed_returns_the_new_list`: `to_text()` is `ok: false` / `reason: step 1 failed…` / `next: The window changed…` / `window: firefox \| Cadastro…` |
| foundation 2: `PolicyQueries` / `PolicyControls` | CHECKED | `test_app_store_prefers_the_policy_engine`: the engine answers (the file says blocked), `change_app(..., clicked=True)`, nothing written; with `StubPolicy` desktop reads and writes the file |
| A1/B6 `image_must_be_refused` | CHECKED | called for the window and for windows on top (`test_image_refusals`) |
| A2/B7 `is_private_window` | CHECKED | `test_private_windows_are_recognized`: Firefox pt, Chrome Incognito/Anônima, the frame name only (Modo anônimo), Edge InPrivate; a Text Editor title with "incognito (anônima)" is not private |
| B8 site from the item | CHECKED | `test_login_permission_uses_the_address_that_chose_the_item` (site_of read another host) |
| F1 `fields_from_link` in open | CHECKED | `test_open_of_a_compose_link_shows_recipients_subject_and_text` (To, Bcc, Subject, Text) |
| F2 Gmail Send / Calendar Save fields | CHECKED (fakes only) | `test_gmail_send_shows_who_gets_what` (the right compose box, To + chip, Bcc, a 579-character text read whole, longer than a list line keeps), `test_gmail_send_that_cannot_be_read_says_so`, `test_calendar_save_shows_date_time_and_guests`, `test_dates_and_times_in_pt_and_en`. Not checked on the live Gmail/Calendar (no Google account in the isolated session; the user's browser is off limits) |
| watch: `ScreenError` with `window_id` | PROVEN | headless zenity dialog, below; `look(window=<id>)` read exactly that dialog; private/new/blocked skipped and repeats counted once: `test_alerts_become_screen_errors_for_readable_windows_only`, `test_a_dialog_window_becomes_a_screen_error`, `test_event_tap_reports_typing_moments_and_alerts` |
| watch: `UserTyped` | CHECKED | the listener gets the real event headless (probe: `('object:text-changed:insert', 'text', focused=False, editable=True)` after an Atspi insert into Text Editor), but headless windows never get the focus, so the FOCUSED gate cannot pass there. Gate and act's own text: `test_typing_is_the_users_unless_act_just_wrote` |
| watch: `FullscreenChanged`, `ActiveWindowChanged.site` | CHECKED | `test_watcher_posts_site_and_fullscreen` (site for Firefox, None for a blocked app; fullscreen false/true/false). Window Calls is not installed (installing extensions is off limits) |
| setup: `InputInUse` | CHECKED | `test_input_in_use_spans_the_portal_session`: `[True, False]` around a portal click. No RemoteDesktop portal headless |
| foundation 3: `OpenTarget.args`, no backend cache | PROVEN | headless `open` Calculator and Text Editor still launch (suite above); `launch.spec_of` rebuilds the launch from the target |
| capture 3: `app_id_from_unit` | CHECKED | `test_app_id_from_the_systemd_unit` (snap scope with uuid, snap service, cgroup line); re-export asked of foundation (requests/desktop.md, foundation 5) |
| daemon wiring | PROVEN | `JARVIS_SUBSYSTEMS=desktop` daemon in the isolated session: started (`● On.`), no "accessibility events not available" warning, the new-app question for Zenity sent; `jarvis quit` clean |

Headless samples (`/tmp/desktop-lab-w3/headless-full.txt`):

```
--- look at a sign-up form ->
window: signup.py | Sign up | accounts.example.com
[2] field "" value="ana"
[3] field "" value=<hidden>
[4] field "" value=<hidden>
[5] button "Create account"
--- act password=generate ->
[0] ok: new password filled and saved in the vault
changed: nothing visible changed
--- question: category send_change, site accounts.example.com, fields {'Window': 'signup.py | Sign up', 'Site': 'accounts.example.com', 'Saves as': 'accounts.example.com'}
--- the app's own check (equal, length) -> True 14

--- ScreenError(app='org.gnome.Zenity', title='Sync', window_id='a1829940.0', text='Sync Erro: disco cheio (<secret>) OK')
--- look(window=<that id>) ->
window: Zenity | Sync
[5] text "Sync"
[10] text "Erro: disco cheio (<secret>)"
[12] button "OK"
```

Measured: a GTK 4 dialog window (zenity) sends no `object:state-changed:showing` or
`window:create` for itself; only the application joins the desktop
(`children-changed:add` on the desktop frame). So dialog windows come from the 2 s poll.

Known limits (new):
- The E2/E4 readers match element names in pt/en (`desktop/forms.py`, `shortcut:`); Gmail
  recipient chips that show only a name (no address) make the question say "Check on
  screen" instead of listing them.
- `UserTyped` is posted by desktop and by watch's own listener until watch drops it.
- `ActiveWindowChanged.site` does not follow tab changes inside the same window.
