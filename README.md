# linux-jarvis

A voice assistant for Ubuntu with GNOME. Say “Jarvis” (or press Super+J), ask for
something, and it does it on your desktop: it opens apps, reads and fills windows, runs
commands, remembers what you taught it and reminds you later.

It runs as `jarvisd`, a systemd user service. The thinking is done by the official
**Claude Code** you already have, signed in to your own account. Every action goes
through a permission engine that lives in this code, out of reach of Claude, your
rules and your MCP servers.

[Português](docs/guide/README.pt-BR.md) · [User guide](docs/guide/user-guide.md) ·
[Security](SECURITY.md) · [Contributing](CONTRIBUTING.md) · [Third-party notices](THIRD_PARTY.md)

> Status: 1.0 in development. The name “Jarvis” may change before the public release; it
> lives in one file (`src/linux_jarvis/brand.py`, see CONTRIBUTING.md).

## What it does

- **Voice and text.** Talk to it, or type `jarvis "open the project"` in a terminal.
  It answers in Portuguese or English, following your system language.
- **Uses your apps.** Reads windows through the accessibility tree, clicks, fills fields
  and switches windows. Mouse and keyboard are used only with your permission, and an
  orange tray icon shows when they are in use.
- **Runs commands** in a read-only box. Commands that change things follow the mode,
  and the ones that send, install or delete ask for your yes by default.
- **Remembers.** Memory is plain text files you can open and fix (`jarvis memory`).
  Tasks that worked become recipes it reuses.
- **Reminders and routines.** At the set time, each reminder runs as a request.
- **Looks on its own** (optional) at allowed apps and offers help; it can only offer,
  never act.
- **Listens to calls** you ask it to, transcribes them and summarizes them.
- **Your MCP servers and rules.** Imports the MCP servers you already use in Claude
  Code; your rules can only make it more careful.

## Requirements

| | |
|---|---|
| System | Ubuntu 24.04 or newer, GNOME on Wayland (the “Ubuntu” session, not “on Xorg”) |
| Machine | 8 GB of memory, 2 GB free disk |
| Claude | Claude Code 2.1.327 or newer, installed and signed in (`claude auth login`) |
| Tools | `uv`, `curl`, `git`, `sha256sum`, `tar` |
| Optional | a microphone; Vaultwarden or Bitwarden with `rbw` for logins |

Developed and run on Ubuntu 26.04 (GNOME 50). Ubuntu 24.04 is not tested yet: its CI job is
written but has not run. KDE and other desktops are not supported in 1.0.

## Install

On a fresh Ubuntu 24.04 or 26.04 desktop, one line (it needs only `wget` and `bash`,
which Ubuntu ships):

```sh
wget -qO- https://raw.githubusercontent.com/KauaLealz/linux-jarvis/main/packaging/get.sh | bash
```

Nothing has to be installed first: the installer brings git, curl, tmux, bubblewrap and
the other system packages, uv, and Claude Code (then opens the Claude sign-in if you are
not signed in). From a checkout it is the same installer:

```sh
packaging/install.sh --dry-run     # every step and command, nothing changed
packaging/install.sh               # install
```

The installer has 11 steps and shows each one before it runs. It uses `sudo` only to
install system packages (step 2) and, on Ubuntu 24.04, an AppArmor profile for the
read-only box (step 3). It also downloads the ACP adapter and the voice models (each file
checked by its hash), installs the Window Calls GNOME extension, turns on app
accessibility and adds two shortcuts: Super+J to talk, Super+Shift+J to stop. Every
setting it changes is saved so removal can put it back.

At the end it asks you to log out and back in. Options: `--yes` (accept the defaults),
`--vaultwarden` (set up `rbw`), `--remove` (see below).

## First run

After you log in again, a terminal opens with the **first analysis**: it checks the
system, Claude Code, app reading and the microphone, lists your apps with a suggested
permission for each (allowed, only when I ask, blocked) and asks for the mode. Nothing is
allowed until you accept. Skip it and every app is asked about the first time it is used.

Run it again any time with `jarvis setup`. Then say “Jarvis, …” or press Super+J.

## Commands

| Command | What it does |
|---|---|
| `jarvis` | Starts in the background; if it is already running, shows the state |
| `jarvis "open the project"` | A request by text, answered right there; Ctrl+C cancels only that request |
| `jarvis talk` | Listens to the next request without the wake word (what Super+J runs) |
| `jarvis quit` | Turns it off |
| `jarvis stop` | Stops whatever it is doing, right now |
| `jarvis mute` / `jarvis mute off` | Closes / opens the microphone |
| `jarvis mode careful\|balanced\|auto` | Changes the mode; `--for 1h` for a while. Loosening asks for a click |
| `jarvis listen` / `jarvis listen off` | Transcribes the app playing sound |
| `jarvis watch 30s\|1m\|5m\|off` | How often it looks at the screen on its own |
| `jarvis status` | What it is doing now; `--json` for scripts |
| `jarvis log` | What it did and who allowed it; `-f` follows live |
| `jarvis undo` | Undoes the last action |
| `jarvis apps` | What each app and site allows |
| `jarvis memory [search]` | Shows, searches and fixes what it remembers, recipes included |
| `jarvis rules` | Opens your rules in your editor |
| `jarvis mcp [import\|on\|off] [name]` | Imports, turns on and off your MCP servers |
| `jarvis setup` | Runs the first analysis again |
| `jarvis doctor` | Checks every part and offers the fix; `--report` writes a file without personal data |
| `jarvis update` | Shows what changes, updates, and rolls back if the new version fails |

Text can come through a pipe: `npm test 2>&1 | jarvis "why did it fail?"`. Add `--json`
for machine-readable answers.

## Modes

| It will… | careful | balanced (default) | auto |
|---|---|---|---|
| Read files, search, open apps, change the volume | does it | does it | does it |
| Click, fill, create and move files | asks | does it | does it |
| Send, publish, install, trash, change settings | asks | asks | warns, does it in 10 s unless you cancel |
| Look at the screen on its own | no | allowed apps | allowed apps |
| Pay, use sudo, type the vault's master password or a code, delete for good, give someone access | only you | only you | only you |

## Privacy

There is no telemetry. Memory, recipes, app notes, the action log, your MCP servers,
your rules and your server addresses stay on your PC. Tokens live in the Ubuntu keyring
and passwords in your vault, never in files.

What leaves your PC:

| Goes to | What goes | What never goes |
|---|---|---|
| Claude, with each request | What you said, the time, the active window's title and the memories on the subject. The window's text goes too when the request is about it, or when it is an allowed terminal or editor | Audio, vault passwords, blocked apps |
| Claude, during a task | What it needs to read: windows, parts of files, items from your MCP servers and the transcript you ask it to summarize | SSH keys, the keyring, browser passwords |
| Claude, in the proactive look | The active window's text, the titles of windows in use and notifications, only from allowed apps | Images, private windows, “only when I ask” apps |
| Microsoft, through Edge TTS | The text to be spoken, like an e-mail summary | Everything else |
| Your MCP servers (for example Plane, Outline) | Its searches and what you approve to create or change | Everything else |

Use of Claude counts against your own plan's limits; `jarvis status` shows the usage.
API keys found in the environment are never passed to Claude Code, so there is no
surprise bill; `jarvis status` warns when Claude Code itself is set to use an API key.

Rules that always hold, in any mode:

- A question shows the real action: command, recipient and content come from the action
  that will run, not from Claude's summary. No answer in 60 seconds means no.
- After it reads text from someone else (a site, an e-mail, a message, a document),
  sending, publishing, installing and deleting ask for your yes, even in auto mode.
- With the screen locked, only “stop” and sound commands work; reminders show no details.
- SSH keys, the keyring, browser passwords and credentials cannot be read.
- Stopping is immediate: “stop everything” (just “stop” while it is talking),
  Super+Shift+J or `jarvis stop`.

## Limits

- **Button meaning.** A click by position does not say what the button does, and an
  unusual name can slip through. That is why payments and sudo always stay with you, and
  every action is in `jarvis log`.
- **Who is speaking.** With the screen unlocked, anyone near the microphone can ask for
  something or say “yes”.
- **A compromised PC.** A malicious program running as your user is out of its reach.
- **What stays with you:** CAPTCHAs, verification codes, the vault's master password,
  payments, banking apps, sudo and deleting for good.
- GNOME on Wayland only; Window Calls must support your GNOME version (`jarvis doctor`
  says when it does not).

## Remove

```sh
packaging/install.sh --remove
```

Removes the service, the environment, the models and the settings it changed (old values
put back), then asks before deleting your memory and configuration.

## License

MIT, see [LICENSE](LICENSE). Dependencies and models keep their own licenses; the
speech-to-text model (NVIDIA Parakeet) is CC BY 4.0. Credits and the full list are in
[THIRD_PARTY.md](THIRD_PARTY.md).
