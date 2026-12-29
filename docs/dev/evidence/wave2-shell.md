# Wave 2 evidence: shell (K06: C1, C5, D1, D2)

Date: 2026-12-28. Machine: Ubuntu 26.04, bubblewrap 0.11.1, Claude Code 2.1.353.
tmux is **not installed** (checked with `command -v tmux` at start and at the end).

## Status

| Requirement | Status | How |
|---|---|---|
| Read box (plan 2021-2040) | PROVEN | real bwrap: write, delete, network fail; `~/.ssh`, keyring, Chrome profile, `.netrc`, Bitwarden flatpak invisible; own pid namespace; no secret variable in any box process (bwrap's pid 1 included). Sockets: cwd under `/run` refused; with cwd under `/tmp`, `/tmp` itself, or the home folder, a host socket, X11 `X0` and ibus refuse the connection (fix pass). Not covered: a socket bound in another network namespace (shortcut in `sandbox.visible_sockets`) |
| Box overhead 4-9 ms | PROVEN, above target | fix pass, same run under load: plan's exact command +9.2/+9.7 ms; ours (21 mounts) +10.2/+11.1 ms. Deviation requested in requests/shell.md (foundation, item 2) |
| Command lists (plan 2043-2061) | CHECKED | 77 classifier cases (fix pass adds `>&file`, folder copies, `$HOME` in rm, secret-printing queries, delete-for-good); categories observed through the real `run` tool below |
| rm -> gio trash | PROVEN | real `run`: file went to the user's trash, note shown (the proof file was then removed from the trash) |
| Auto-run files read-only | PROVEN for files and folders that exist; CHECKED + PROVEN by category for missing files | real bwrap write box: `.bashrc` and Jarvis config unchanged after append, move, delete; `~/.config/autostart/evil.desktop` not created. A missing file (`~/.bash_profile`) is not mounted: `cp -r x/. ~/` and `>&~/.bash_login` are now sensitive (real `run`, scratch home, file not created) |
| C1 find files | PROVEN | `grep -ril` in the box through the `run` tool |
| C1 what makes the PC slow | PROVEN | `ps ... \| head` (ps outside the box, the rest inside), `free`, `uptime` |
| C1 change a setting and undo | PROVEN on an isolated settings backend | real `gsettings` with `GSETTINGS_BACKEND=keyfile`; undo payload logged; undo run; the user's real setting untouched |
| C6 (shell part) verify before "done" | PROVEN for redirects, `tee`, gsettings, gio trash/rm, cp, mv, mkdir, touch | those report `check:` lines read back from the system. Not checked after: `git` commands and other edits off those lists, and anything typed in a terminal (which is why terminal changes now ask first) |
| C5 terminals | CHECKED | tmux missing: fake tmux, control-mode parser, state rules; the tty-wait signal (`wait_woken`) observed on a real pty |
| D1 open project + brief with memory | CHECKED | brief file, settings file, typed line (unit); the settings file itself PROVEN in the real run |
| D2 permission with Allow/Deny, final message | PROVEN | real Claude Code run: hook -> `jarvis _hook` -> daemon -> notification with buttons -> click Allow -> command ran -> Stop -> final message |
| Jarvis never approves by itself | CHECKED + PROVEN | no click -> empty answer (unit); daemon down -> exit 0, empty stdout (real CLI); `terminal send` into a Claude Code terminal that is not idle fails with `shell_cc_busy` (unit, fix pass; not run against a live claude) |
| Terminal commands that change something ask first | PROVEN through the tool | fix pass: `terminal open` with `echo x > notes.txt` reaches the policy as sensitive (no write box in a terminal) |

## Tests

```
$ uv run pytest tests/unit/shell tests/test_import_boundaries.py tests/contract -q   (fix pass)
147 passed in 4.90s
$ uv run ruff check ... && uv run ruff format --check ...   -> All checks passed! 18 files already formatted
$ uv run pyright src/linux_jarvis/shell src/linux_jarvis/tools/run.py src/linux_jarvis/tools/terminal.py tests/unit/shell
0 errors, 0 warnings, 0 informations
```

`tests/unit/shell/test_sandbox.py` runs the real bwrap (read-only, temp folders only).

## Box overhead

```
bash -c true: median 1.7 ms
plan's exact bwrap command: median 10.6 ms   (+8.9 ms)
read box as built (16 tmpfs mounts): median 12.7 ms, p90 17.4 ms   (+11.0 ms)
write box (no protected paths): +5.2 ms
```

## C1 and C6 through the real run tool

Script `/tmp/shell-proof/c1_proof.py`: `tools.call("run", ...)` -> `authorized` (a printing
policy that allows all but user_only) -> `ShellImpl` -> bwrap. Run with
`JARVIS_HOME=/tmp/shell-home-c1 GSETTINGS_BACKEND=keyfile XDG_CONFIG_HOME=/tmp/shell-proof/xdg`.

```
## find files by subject: run({'command': 'grep -ril invoice .', 'cwd': '/tmp/shell-proof/docs'})
  [policy] run category=read
  exit: 0
  ./plumber.txt
  ./nov.txt
## slow PC: run({'command': 'ps -eo comm,%cpu,%mem --sort=-%cpu | head -4 | cut -c1-40'})
  [policy] run category=read
  exit: 0
  COMMAND         %CPU %MEM
  MainThread       204  2.6
  ...
## slow PC: run({'command': 'free -h | head -2; uptime'})
  Mem:            14Gi        11Gi       1.0Gi ...   load average: 3.17, 3.61, 2.51
## secrets: run({'command': 'ls -A ~/.ssh | wc -l; ls ~/.local/share/keyrings | wc -l'})
  0
  0                                   (both folders have files outside the box)
## run({'command': 'gsettings get org.gnome.desktop.interface color-scheme'})
  'default'
## run({'command': 'gsettings set org.gnome.desktop.interface color-scheme prefer-dark', 'changes': True})
  [policy] run category=send_change
  [log] undo={'steps': [{'gsettings': 'org.gnome.desktop.interface color-scheme', 'value': "'default'"}], 'complete': True}
  exit: 0
  check: org.gnome.desktop.interface color-scheme is now 'prefer-dark' (was 'default')
## undo: run({'command': 'gsettings set org.gnome.desktop.interface color-scheme default', 'changes': True})
  check: org.gnome.desktop.interface color-scheme is now 'default' (was 'prefer-dark')
## run({'command': 'rm ~/jarvis-proof-trash-me.txt', 'changes': True})
  [policy] run category=send_change summary='run gio trash -- ~/jarvis-proof-trash-me.txt'
  [log] undo={'steps': [{'untrash': '/home/user/jarvis-proof-trash-me.txt'}], 'complete': True}
  note: rm replaced by gio trash
  check: /home/user/jarvis-proof-trash-me.txt is gone
## run({'command': 'sudo true', 'changes': True})
  [policy] run category=user_only
  ok: false / reason: only the user can do this
## run({'command': 'touch ~/should-not-exist.txt'})
  touch: cannot touch '/home/user/should-not-exist.txt': Read-only file system
  hint: the read-only box blocks writes; run again with changes=true to write
real user setting before: 'prefer-dark', after: 'prefer-dark'
/tmp/shell-proof/xdg/glib-2.0/settings/keyfile: color-scheme='default'
```

## D2 hook round trip with a real Claude Code run (1 of 2 allowed calls)

Setup, all isolated from the user's session:

- a private `dbus-daemon --session` and a fake `org.freedesktop.Notifications` server
  (`/tmp/shell-proof/fake_notify.py`) that logs each notification and "clicks" the button named
  in `$FAKE_CLICK` by sending `ActionInvoked` after 0.5 s;
- the daemon: `JARVIS_HOME=/tmp/shell-home JARVIS_SUBSYSTEMS=shell DBUS_SESSION_BUS_ADDRESS=<private> uv run jarvis`;
- `jarvis status` / `jarvis doctor`: shell's checks listed (box ok, tmux missing with
  `sudo apt install tmux`, terminal app ok, gio ok, claude ok);
- Claude Code started in a private pseudo-terminal (no window), clean environment (no `CLAUDE_*`,
  `ORCA_*` or D-Bus variables), in `/tmp/shell-cc/site`:
  `claude --settings /tmp/shell-home/run/jarvis-cc-hooks.json --permission-mode default --model haiku "Use the Bash tool to run exactly ... touch hello.txt ..."`.

Notification log:

```
{"summary": "Claude Code asks for permission", "body": "site\ntouch hello.txt\n(Create empty file hello.txt)", "buttons": ["", "Allow", "Deny"], "urgency": 2}
{"clicked": "Allow"}
{"summary": "Claude Code finished", "body": "site: Feito. O comando `touch hello.txt` rodou sem saída, então o arquivo foi criado."}
```

Claude Code's screen showed `Allowed by PermissionRequest hook`, and `/tmp/shell-cc/site/hello.txt`
exists (0 bytes). Elapsed 6.6 s. Also observed: the terminal dialog ("Do you want to proceed?")
shows while the hook waits; the hook's answer wins.

Deny and fallback through the real CLI and socket:

```
$ echo '{"hook_event_name":"PermissionRequest","tool_name":"Bash","tool_input":{"command":"git push --force"},...}' \
    | JARVIS_TERMINAL_ID=t1 jarvis _hook permission          # FAKE_CLICK=Deny
{"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": {"behavior": "deny", "message": "Denied by the user in Jarvis", "interrupt": false}}} exit=0
$ echo '{}' | JARVIS_HOME=/tmp/shell-nobody jarvis _hook permission
(no output) exit=0    -> Claude Code asks in its own dialog
```

## Fix pass: review findings through the real tools

Script `/tmp/shell-proof/fix_proof.py`: `tools.call` -> a policy that acts like Balanced mode
(read, open and edit run; anything else is refused and printed) -> `ShellImpl` -> bwrap. Run with
`JARVIS_HOME=/tmp/shell-home-fix`. Secret checks only count; nothing secret is printed.

```
## F1 session bus with cwd under /run: run({'command': 'gdbus call --session ... GetId', 'cwd': '/run/user/1000'})
  [policy] run category=read
  ok: false
  reason: commands without changes cannot run in /run/user/1000: /run holds the desktop's sockets
## F1 host socket under a /tmp cwd (cwd=/tmp/shell-fixproof)       -> ConnectionRefusedError
## F1 X11 /tmp/.X11-unix/X0 and the host socket with cwd=/tmp       -> ConnectionRefusedError (both)
## F1 a socket in the home folder (~/.cache/ibus/dbus-*)           -> ConnectionRefusedError
## F2 ps auxe | grep -cE '(TOKEN|API_KEY|SECRET)='                  -> 0   (review: 39; the first fix run still
     showed 1 per variable from bwrap's own pid 1, fixed by starting bwrap with a clean environment)
## F2 ps aux | wc -l (ps outside the box still works)               -> 612
## F2 nmcli connection show --show-secrets x 2>&1 | wc -l           -> runs in the box: 1 line (an error, no D-Bus)
## F6 ls -A ~/.var/app/com.bitwarden.desktop | wc -l                -> 0
## F5 rm -r "$HOME/.config" (changes)          [policy] run category=sensitive
## F11 git clean -fdx (changes)                [policy] run category=user_only
## F8 terminal open "echo x > notes.txt"       [policy] terminal category=sensitive
## F3 cp -r x/. ~/ (scratch home, x/.bash_profile inside)   [policy] run category=sensitive
## F4 git --version >&~/.bash_login (scratch home)          [policy] run category=sensitive
## F7 tee notes.txt (changes, empties the file)
  [policy] run category=edit
  [log] undo={'steps': [{'restore': '/tmp/shell-home-fix/state/undo/.../0-notes.txt', 'to': '/tmp/shell-fixproof/home/notes.txt'}], 'complete': True}
  check: /tmp/shell-fixproof/home/notes.txt exists
scratch ~/.bash_profile exists: False | ~/.bash_login exists: False
```

Overhead (`/tmp/shell-proof/overhead2.py`, 60 runs each, twice, machine under load from 11 agents):

```
mounts in the built box: 21
bash 2.6 ms | plan's command 11.8 ms (+9.2) | built 13.7 ms (+11.1)
bash 2.7 ms | plan's command 12.4 ms (+9.7) | built 12.9 ms (+10.2)
```

A first try unset the secrets with an `env -u ...` prefix; it cost about 3 ms, so the clean
environment is passed at spawn instead (`sandbox.box_env`).

## Not done and why

- **Terminals live (C5) and opening a project terminal (D1)**: tmux is not installed and installing
  it needs apt. The tmux commands, control-mode client and window launcher are unit-tested with a fake
  tmux; they never ran against a real tmux server. Run `tests/unit/shell/test_terminal.py` plus a
  manual `terminal open` once tmux is in.
- **Brief with real memory**: the memory subsystem is another owner's; tested with a fake lookup.
- **Speaking the final message**: shell notifies and posts `ClaudeCodeHook`; voice speaks it
  (request in docs/dev/requests/shell.md).

## Wave 3 follow-ups

Date: 2026-12-28. `command -v`: bwrap /usr/bin/bwrap; **tmux missing**; **playerctl missing**.

| Item | Status | How |
|---|---|---|
| requests/shell.md hook timeouts: `PERMISSION_TIMEOUT = protocol.HOOK_TIMEOUT - 10` | PROVEN | value read from the real modules (140.0 = 150.0 - 10); unit test keeps them in step |
| requests/watch.md 3: `TerminalStateChanged.command` = the command that just finished | CHECKED; live run BLOCKED (needs: `sudo apt install tmux`) | fake tmux: `make test` typed by Jarvis -> finished event names it; a program the user started -> its name (`sleep`); a line typed >5 s before the next start is not reused (`vim`); `command` only on running/asking -> idle/exited |
| requests/policy.md shell: `read_only_paths` read-only in the box, keep `details["touches"]` | PROVEN | real `run` tool + real bwrap write box (scratch `JARVIS_HOME`): `echo evil > $state/policy/applied.toml` and into the config dir fail with "read-only file system"; file unchanged; the real engine sees the touch and answers user_only |
| requests/voice.md 11: voice's sound lines are simple sound commands | PROVEN for the category and balanced mode; locked screen PROVEN for wpctl/playerctl, refused by policy for busctl/loginctl | real `run` tool -> real policy engine facts + decision table (origin voice). The commands were **not executed** (no volume change, pause or screen lock on the user's desktop). busctl/loginctl while locked need policy's `is_sound_command` (asked in requests/shell.md) |

Changes: `shell/claude_code.py` (constant), `shell/terminal.py` (`typed`/`running` per terminal,
`TYPED_FRESH = 5 s`, `command` in the event), `shell/commands.py` (`SOUND_LINES`,
`is_sound_command`, `autorun_paths(home, config_dir, *read_only)`, `classify(read_only=...)`),
`shell/service.py` (passes `policy.apps.read_only_paths(paths)` to both), `shell/sandbox.py`
(a missing `policy` folder is created empty before the mount, like `autostart`).

```
$ uv run pytest tests/unit/shell tests/test_import_boundaries.py tests/contract -q
166 passed in 4.90s
   (one run of ~17 had "1 failed, 165 passed"; not reproduced in 16 reruns with -rf, so the
   failing test is unknown. Other owners were editing shared files at the same time.)
$ uv run ruff check <shell paths> && uv run ruff format --check <shell paths>
All checks passed!   18 files already formatted
$ uv run pyright src/linux_jarvis/shell src/linux_jarvis/tools/run.py src/linux_jarvis/tools/terminal.py tests/unit/shell
0 errors, 0 warnings, 0 informations
```

Script `/tmp/shell-proof/wave3_proof.py`, run with `JARVIS_HOME=/tmp/shell-home-w3`:
`tools.call("run", ...)` -> a gate that asks the real `policy.engine.Engine` (`facts` +
`rules.decide`, no notification) and prints it -> refuses (sound lines) or executes (item 3)
-> `ShellImpl` -> bwrap. Output (sound lines condensed: each line printed the same verdict):

```
## item 1: protocol.HOOK_TIMEOUT=150.0 claude_code.PERMISSION_TIMEOUT=140.0
## item 4: voice sound lines, origin voice, changes=true, screen locked=False
  wpctl x3, playerctl x2:      [real policy] mode=balanced locked=False category=edit sound_command=True -> DO (mode:balanced)
  busctl Pause/Next, loginctl: [real policy] mode=balanced locked=False category=edit sound_command=False -> DO (mode:balanced)
## item 4: ... screen locked=True
  wpctl x3, playerctl x2:      [real policy] mode=balanced locked=True category=edit sound_command=True -> DO (mode:balanced)
  busctl Pause/Next, loginctl: [real policy] mode=balanced locked=True category=edit sound_command=False -> REFUSE (locked)
## item 3: write into $state/policy through the real write box (executed)
  [real policy] mode=balanced locked=False category=user_only sound_command=False -> USER_ONLY (user_only)
  exit: 1
  bash: linha 1: /tmp/shell-home-w3/state/policy/applied.toml: Sistema de arquivos somente para leitura
  check: /tmp/shell-home-w3/state/policy/applied.toml exists
  applied.toml now: 'original\n'
  [real policy] mode=balanced locked=False category=user_only sound_command=False -> USER_ONLY (user_only)
  exit: 1
  bash: linha 1: /tmp/shell-home-w3/config/apps.toml.new: Sistema de arquivos somente para leitura
  check: /tmp/shell-home-w3/config/apps.toml.new does NOT exist
```

Before this change the same busctl and loginctl lines classified as sensitive ("busctl is not
on the lists"), which balanced mode asks about.

Not done and why:
- **Live terminal events with `command`**: tmux is not installed (needs `sudo apt install tmux`).
- **Running the sound lines for real**: they would change the user's volume, pause their music
  or lock their screen. Their category and the policy verdict are proven; the commands are not.
- **Exit code of a command that fails at a live prompt**: tmux 3.6 does not report it, so
  watch's failed-command trigger still fires only when the pane itself dies (told watch).
