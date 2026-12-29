# Desktop + watch fix pass (after the acceptance run)

Date: 2026-12-29. Status words as in `acceptance.md`: PROVEN (seen in a real channel),
CHECKED (tests or fakes only), BLOCKED, NOT DONE. No real Claude call was used. Desktop
work ran only in the isolated headless GNOME (`tests/desktop/probe_headless_run.sh`,
private session bus, empty private system bus, private XDG dirs, `PROBE_HOME` under
`/tmp/jdw`); the user's desktop, dconf, mouse, keyboard, mic and speakers were not touched.

## 1. App identity: an interpreter is never the app (task 30) - PROVEN (lab)

Root cause: `AppResolver.resolve` (the one function every window's app id comes from, and
so every `apps.toml` lookup) had only the accessible name of a script's app, "python3".
No desktop file has that id, so it ran Gio's fuzzy search, which returns
`python3.14.desktop` (Python's own, NoDisplay). Every Python GTK app became `python3.14`,
and a permission for one covered all of them.

Fix (`desktop/windows.py` `AppResolver.resolve`, `desktop/appid.py`, `desktop/atspi.py`):

- Order: systemd scope, the window's app id / WM_CLASS (Window Calls), the app's own id in
  the accessibility tree (GTK 4 gives its GApplication id; `Frame.app_id`, read once per
  process), the accessible name, then the script an interpreter runs.
- A generic name (python*, pypy, node, deno, bun, java, gjs, electron, ruby, perl, php,
  lua, sh/bash/dash/zsh/fish/ksh, env, and GTK's "Unnamed") is never looked up, never
  searched, and a desktop file named like one (`python3.14.desktop`) is never accepted.
- Fallback for a generic name: the script (`python3 /x/painel.py` -> `painel`, `-m pkg`,
  `-jar x.jar`); with no program named (`python3 -c ...`), `<name>-<pid>`, so the person is
  asked about that process alone. Never "unknown", which the new-app gate lets through.

```
$ PROBE_HOME=/tmp/jdw/lab2 tests/desktop/probe_headless_run.sh uv run --no-sync python tests/desktop/probe_app_identity.py
frame 'Sem nome': accessible name 'Unnamed', accessible id '' -> app 'Unnamed-2276966' (Unnamed-2276966)
frame 'Prova 15': accessible name 'python3', accessible id 'br.dev.jarvis.Prova15' -> app 'br.dev.jarvis.Prova15' (br.dev.jarvis.Prova15)
frame 'Prova 30': accessible name 'python3', accessible id 'br.dev.jarvis.Prova30' -> app 'br.dev.jarvis.Prova30' (br.dev.jarvis.Prova30)
frame 'erro.txt (/tmp/jarvis-appid-qpfy0guj) - Editor de Texto': accessible name 'gnome-text-editor', accessible id 'org.gnome.TextEditor' -> app 'org.gnome.TextEditor' (Text Editor)
```

The probe runs the original task 15/30 fixture without `set_prgname` and without a desktop
file (the harness now adds both; the product no longer depends on them). Before the fix the
same frames gave `python3.14` (acceptance.md, tasks 15 and 30). Tests:
`tests/unit/desktop/test_app_identity.py` (15 cases; it imports helpers that did not exist
before, and its fake Gio returns `python3.14.desktop` for "python3" as this machine does).
`tests/desktop/test_headless_gnome.py` allowed `python3.14` to reach its own GTK 4 apps; it
now allows `org.example.Pw` and `org.example.Shop`, their real ids.

## 2. Tasks 11, 14, 15 in the headless GNOME: lab limits, not product bugs - CHECKED

Each one was reproduced in the lab with small probes (scratch, `/tmp/jdw/probe_*.py`).

| Task | What failed | Finding | Kind |
|---|---|---|---|
| 11, 15 (first try) | new-app question unanswered | The notification has nobody to click it in the lab | harness: note for tests/tasks in `requests/integration.md` "From desktop + watch" |
| 14 | "no window is active" | The lab shell starts in the overview (`OverviewActive` = true) and keeps the focus on "Main stage". With a session mode without the overview (`hasOverview: false`, tried in a copy of the recipe) the overview is gone, but mutter still focuses no window started without an activation token: every frame lacks ACTIVE. The Atspi fallback reports this correctly; there is no window to pick | lab |
| 11 | `act` fill: Firefox "not accepting the text" | Firefox answers `set_text_contents` and `insert_text` with True but the field stays empty (read after 0.05, 0.3, 1 and 2 s; focus first changes nothing) while its window is not focused. The paste/keyboard fallback needs the RemoteDesktop portal: in the lab `xdg-desktop-portal-gnome` exports only `impl.portal.Settings` (also with `XDG_CURRENT_DESKTOP=GNOME` and the activation environment set), so there is no keyboard path | lab |
| 15 | window picture failed, nothing clicked | Two lab limits: no window position (Wayland clients and Atspi `get_extents(SCREEN)` give 0,0; only Window Calls knows it) and no Screenshot backend (portal: "No such interface impl.portal.Screenshot"; `org.gnome.Shell.Screenshot`: AccessDenied). The product refuses with the fix "Turn on the Window Calls extension" | lab (+ Window Calls is required for C4, as designed) |

Probe output (lab, original recipe):

```
after image app: [('gnome-shell', 'window', 'Main stage', ['focused', 'showing', 'visible']),
  ('gnome-text-editor', 'frame', 'erro.txt (/tmp/jdw) - Editor de Texto', ['showing', 'visible']),
  ('python3', 'frame', 'Prova 30', ['showing', 'visible'])]
shell screenshot ERR ... AccessDenied: Screenshot is not allowed (9)
frame ('Firefox', 'Cadastro - Prova 11 — Mozilla Firefox', False) entries 3
  set_text_contents -> True reads ["''", "''", "''", "''"] name 'Cidade'
  insert_text -> True read '' count 0
gdbus ... org.gnome.Shell OverviewActive -> (<true>,)       # original recipe
gdbus ... org.gnome.Shell OverviewActive -> (<false>,)      # with --mode=jarvis-lab
gdbus introspect ... impl.portal.desktop.gnome -> interface org.freedesktop.impl.portal.Settings (only)
```

The session mode without the overview was not kept in `probe_headless_run.sh`: it did not
change any of these outcomes, and with it `test_generated_password_goes_into_the_real_password_fields`
failed twice in a row (the window listing passed 2 s and returned no window) while the
original recipe passes 9 of 9. Not investigated further.

What would make these tasks runnable in a lab: Window Calls unpacked into the lab's own
`XDG_DATA_HOME` (needs the person's yes; it would give focus, position and Activate), or run
11, 14 and 15 in the real session.

## 3. Atspi listeners: time gate first, one text-changed listener - CHECKED + PROVEN (lab)

`atspi.EventTap._on_event` checks the gate before touching `event.source`: one text-changed
source per 0.1 s (0.5 s after a "typed" moment), at most 30 showing sources a second
(`window:create` counts too), and nothing for 2 s after a call that timed out. Watch starts
its own `TypingListener` (same gate) only when the desktop backend is not built, so with
desktop running there is one text-changed listener, and watch gets `UserTyped` from desktop,
which also leaves out act's own fills. Shortcut (in the docstring): an in-page alert inside a
burst of more than 30 showing events in one second can be missed; dialogs that are windows
still come from the 2 s poll.

Tests: `test_event_tap_gates_time_before_calling_into_the_source` (500 text-changed events
in one instant make 1 call; 500 showing events make 30; a timeout stops calls for 2 s),
`test_one_text_changed_listener_for_the_daemon[True|False]`. The real zenity dialog still
becomes a `ScreenError` in the lab (`test_a_real_error_dialog_becomes_a_screen_error`).

## Runs

```
$ uv run pytest -q tests/unit/desktop tests/unit/watch tests/test_import_boundaries.py tests/contract
217 passed in 19.12s
$ uv run pytest -q -m "not desktop and not audio"
1356 passed, 25 deselected, 2 warnings in 169.13s
$ PROBE_HOME=/tmp/jdw/lab3 tests/desktop/probe_headless_run.sh .venv/bin/python -m pytest -q -m desktop tests/desktop
9 passed, 1 warning in 18.35s
$ uv run ruff check <paths> && uv run ruff format --check <paths> && uv run pyright <paths>
All checks passed! / 48 files already formatted / 0 errors, 0 warnings, 0 informations
```
