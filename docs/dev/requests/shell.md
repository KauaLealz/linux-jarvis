# Requests from shell (K06)

Changes the shell module needs from other owners. Shell works around each one locally.

## policy: apply the shell undo payload in `jarvis undo`

`run` with `changes=true` returns `CommandOutput.undo` (and `Done.undo`) in this shape
(`shell/effects.py`). Steps are already in the order to apply them (last change first):

```json
{"steps": [
  {"gsettings": "org.gnome.desktop.interface color-scheme", "value": "'default'"},
  {"restore": "/state/undo/<id>/0-notes.txt", "to": "/home/ana/notes.txt"},
  {"trash": "/home/ana/new-folder"},
  {"move": "/home/ana/new/a.txt", "to": "/home/ana/a.txt"},
  {"untrash": "/home/ana/old.txt"}
 ],
 "complete": true}
```

- `gsettings`: `gsettings set <schema> <key> <value>` (value is in GVariant text, as `gsettings get` printed it).
- `restore`: copy the file back over `to`.
- `trash`: `gio trash <path>` (it was created by the command).
- `move`: `mv -n <move> <to>`.
- `untrash`: find the item in `gio trash --list` whose original path is the given one, then
  `gio trash --restore trash:///<name>`.
- `complete: false` means the command failed part way; only steps that really happened are listed.

Run them through `tools.call("run", ...)` so the auto-run files stay protected.

**Done (policy, wave 3):** `jarvis undo` runs each step in order as one command through
`tools.call("run", {"command", "changes": true})` under a CLI request (`policy/undo.py`
`step_command`): `gsettings set`, `cp -pf --` (copy must be inside the undo dir), `gio trash`,
`mv -n --` (refused first when the target exists), and `gio trash --restore trash:///<name>`
(the name is read from the freedesktop trash's `.trashinfo`, not from `gio trash --list`). The
first failing step stops the rest and says how many were done. Steps are logged as part of the
undo, so the next `jarvis undo` does not undo them.

## foundation: deviations to record in docs/dev/deviations.md

1. **Fourth Claude Code hook.** `UserPromptSubmit` is added to `Stop`, `Notification` and
   `PermissionRequest` (plan 2073). It prints nothing; it tells the terminal state that Claude Code
   is working again after a stop. Without it a Claude terminal stays "idle" after the first answer.
2. **More secret folders hidden in the read box** than plan 2027: other browsers, keyring, rbw,
   Bitwarden, password-store, cloud CLIs, `~/.claude`, `~/.docker`, `~/.config/gh`, and files
   `.netrc`, `.git-credentials`, `.claude.json`, `.npmrc`, `.pypirc`, `.pgpass`, `.my.cnf`.
   Variables whose name looks like a secret (`TOKEN`, `SECRET`, `PASSW`, `API_KEY`, ...) are unset.
   Flatpak and snap copies of browsers and password managers (Bitwarden, KeePassXC, 1Password,
   Chromium, Brave, ...) are hidden too, and every listening Unix socket the box would see
   (from `/proc/net/unix`: ibus, app sockets in the home folder, X11 when cwd is `/tmp`) gets
   `/dev/null` mounted over it. bwrap starts with the secret variables already removed, because
   `--unsetenv` leaves them in bwrap's own pid 1, which `ps e` in the box prints.
   Cost measured in the same run under load (fix pass): the plan's exact command +9.2 to +9.7 ms;
   ours (21 mounts on this machine) +10.2 to +11.1 ms (target 4-9 ms).
3. **tmux through its CLI, not libtmux.** libtmux 0.70 is synchronous (`subprocess.run`) and has no
   event API; shell runs `tmux -L jarvis ...` as asyncio subprocesses and reads one control-mode
   client per session. The `libtmux` dependency is unused by shell: keep or drop it (your call).
4. **Readers with `changes=true` count as sensitive** (faithful to plan 2055: not on any list).
   `echo`/`printf`/`tee` into a file count as edits. Claude should use `changes=false` to read.
5. **System queries also run outside the box as the first stage of a pipe.** In
   `ps aux | head` only `ps` runs outside; the rest stays in the box and reads its output.
   Without this the box's own pid namespace would make "what makes the PC slow" silently wrong.
   The list also has `ps`, `top -b`, `pgrep`, `ss`, `ip ... show`, `localsearch search`.
6. **The box hides /tmp** (plan 2025), so files under /tmp are visible only when they are under
   `cwd` (re-mounted read-only).
7. **`.git/config` is classified as sensitive when written, but not mounted read-only**:
   `git push -u` and `git fetch` write it.
8. **Missing protected folders are created empty** before a write (`~/.config/autostart`,
   `~/.config/systemd`, ...), so a command cannot create them with a file inside. A missing
   protected *file* (`~/.bash_profile`) is only classified, not mounted: any write to it, a
   `>&file` redirect to it, or a folder copy into a folder that would hold it (`cp -r x/. ~/`)
   is sensitive. A mount point would leave an empty file, and an empty `~/.bash_profile`
   stops bash from reading `~/.profile`.
9. **Changes typed into a terminal are at least sensitive** (plan 1757 says "the same category
   as run"). A terminal has no write box: the files that run by themselves are not read-only
   there, no undo copy is kept and nothing is checked after. Reads and opening Claude Code keep
   their category.
10. **The read box refuses a cwd under `/run`** (the session bus, the Jarvis socket and the
   other desktop sockets live there). `changes=true` still works there, classified like any change.
11. **A Claude Code terminal takes typed text only while it is idle** (D2). Text plus Enter
   in its permission dialog would pick the highlighted "Yes"; `terminal send` to a busy Claude
   Code terminal fails with `shell_cc_busy`.
12. **System queries that print secrets stay in the box**: `ps` with BSD `e` (environment),
   `nmcli -s/--show-secrets`, `systemctl show` without `-p` or with Environment/Exec
   properties, and `ss -K` (it kills sockets). In the box they see nothing.

## foundation (or voice/setup): a shared "notify with buttons" service

`shell/notify.py` owns a small desktop-notifier wrapper (`notify`, `choose(options, timeout)`),
because no shared notification service exists yet. When the notification `AskChannel` lands,
expose the same two calls and shell will switch. Verified: the `on_pressed` callback of
desktop-notifier 6.3.0 fires (private D-Bus, fake server sending `ActionInvoked`).

**Done (voice, wave 3):** `linux_jarvis.audio.ask.notify(title, body)` and
`ask.choose(title, body, options, *, timeout, urgent=False) -> str | None` (the option pressed;
None on timeout, dismissal or no server; the notification is closed afterwards). Options other
than yes/no/cancel/go show as they are, so `("Allow", "Deny")` returns `"Allow"`/`"Deny"`.
Plain D-Bus (`dbus-fast`), not desktop-notifier.

## foundation: keep the hook timeouts in step

`cli._hook` waits 150 s for the daemon; shell waits `claude_code.PERMISSION_TIMEOUT = 140` s for a
click, then answers nothing so Claude Code shows its own dialog. If the CLI timeout changes, change
this constant too (or export one constant from `protocol.py`).
**Done (wave 3):** `claude_code.PERMISSION_TIMEOUT = protocol.HOOK_TIMEOUT - 10`.

## policy: sound lines voice runs while the screen is locked

Shell now classifies voice's lines as edits ("simple sound command", `commands.SOUND_LINES`).
With the screen locked, `engine.is_sound_command` lets the `wpctl set-volume` and
`playerctl --all-players pause|next` lines through, but refuses these two (`decided_by=locked`,
seen through the real engine in wave 3):

- `busctl --user call org.mpris.MediaPlayer2.<name> /org/mpris/MediaPlayer2 org.mpris.MediaPlayer2.Player Pause|Next`
  (voice's fallback without playerctl; `<name>` matches `[A-Za-z0-9_.-]+`). `busctl` cannot
  go into `SOUND_COMMANDS` by subcommand (its first word is `call`): match the whole line.
- `loginctl lock-session` (V6 "travar a tela"; harmless while locked). Plan 1915 lists only
  stop and sound commands, so this one is your call.

## setup: installer and doctor

- Install `tmux` and `bubblewrap` (plan 2740) and, on Ubuntu 24.04, the AppArmor profile bwrap needs
  (plan 2741). On this 26.04 machine bwrap works without a profile.
- `ShellService.doctor_check()` returns: read-only box works, tmux, terminal app, gio, claude.

## voice / core: speak the Claude Code events

Shell posts `ClaudeCodeHook` (hook="Stop", payload has `last_assistant_message`, `cwd`) and
`TerminalStateChanged` on the bus, and shows notifications itself. Voice may speak
"Claude Code finished in <project>" on `Stop` (plan 2077, "o Jarvis avisa").

## core: how to delegate code (D1)

The brain calls `terminal(action="open", command="claude '<task>'", cwd="<project folder>")`.
Shell adds up to 5 memory items found by the folder name (`backends.memory.recall(name)`),
writes the brief to `$runtime/jarvis-brief-<id>.txt` and types
`claude --settings $runtime/jarvis-cc-hooks.json "$(cat <brief>)"`. Flags that approve on the
user's behalf (`--dangerously-skip-permissions`, `--permission-mode bypassPermissions|acceptEdits`,
`--allowedTools`) are user-only.

## policy: apply the `command` undo step (fix pass, P7/C1 settings undo)

`run` now keeps the old value of settings changed by commands other than `gsettings set/reset`
(`shell/effects.py` `setting_queries`): `dconf write/reset`, `powerprofilesctl set`,
`xdg-settings set`, `xdg-mime default`, `pactl set-default-sink/-source`, `pactl set-sink-mute`,
`pactl set-sink-volume`, `nmcli radio`. Each becomes one step:

```json
{"command": "dconf write /org/gnome/desktop/interface/color-scheme ''\"'\"'default'\"'\"''",
 "setting": "dconf /org/gnome/desktop/interface/color-scheme", "value": "'default'"}
```

`command` is the whole line that puts the old value back (already shell-quoted). Needed in
`policy/undo.py` `step_command`, before the final `raise _fail("unknown", ...)`:

```python
if "command" in step:  # a setting other than gsettings (shell/effects.py setting_queries)
    return str(step["command"])
```

It runs like the other steps, through `tools.call("run", {"command", "changes": true})`, so it
is classified and asked like any command (all of these are SEND_CHANGE). Until policy adds it,
`jarvis undo` of such an action stops at that step with "unknown". `gsettings reset-recursively`
needs nothing new: it records plain `gsettings` steps, only for the keys the reset changed.

**Done (policy, fix pass):** `step_command` returns `step["command"]`; it runs through `run`
like the other steps (`tests/unit/policy/test_undo.py`).
