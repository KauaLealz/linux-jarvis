# Wave 2 evidence: setup (K05, K19, K28; P1, P2, I1 1.0 part, I6, doctor, update)

Machine: Ubuntu 26.04 LTS, GNOME Shell 50.1 on Wayland, i7-13620H, 14.8 GB. User name and
home are masked as `<user>`. Real Claude calls: 0. Nothing was installed; no setting was
changed; the tray icon was not shown on the live desktop (the AppIndicator gir is missing).

## Status per requirement

| Code | What | Status |
|---|---|---|
| P1 | System, Claude Code, microphone and every app with a window in under 5 s, no Claude | PROVEN: real analysis through the daemon socket, 0.04-0.06 s (0.08-0.2 s cold in a fresh process) |
| P2 | Suggestion per app; finance and passwords blocked, chat and e-mail "only when I ask" | PROVEN on this machine (Bitwarden, Passwords and Keys blocked; Discord on_request); 13/13 on the plan's groups CHECKED (unit, real .desktop categories) |
| P1/P2 screen | First-run screen exactly as plan 288-305; Enter / A / Esc; mode choice | PROVEN headless against the real daemon with the real policy and setup subsystems (fix pass, below). A looser mode waiting for the click: CHECKED (real policy in the daemon, notification replaced by a journal) |
| P2 re-run | `jarvis setup` again keeps saved answers; only new apps get a suggestion (plan 214-216) | PROVEN headless against the real daemon (fix pass): 0 rows changed before any key, 1 tightening sent with `first_run=false` |
| P2/P5 apps | `jarvis apps` (plan 526-538): arrows, / search, Enter saves only changes, Esc quits | PROVEN headless against the real policy (fix pass). Loosening prints policy's "Click Allow" message: CHECKED (journal notification) |
| re-run | System part runs again after an Ubuntu update | CHECKED (unit: fingerprint change triggers a new analysis at start) |
| doctor | `jarvis doctor` aggregates checks and offers fixes; `--report` without personal data | PROVEN (real daemon; fix pass report scanned against this machine's 9 MCP names, 43 app names, 50 project names: 0 hits, user/host/home 0 hits). Fixes CHECKED only (running them would change the user's settings); the Window Calls fix now uses `enabled-extensions` like install.sh |
| update | Show changes, install side by side, switch, roll back if no answer in 30 s; database copy back on rollback | CHECKED (unit with real git repos, fake uv/systemctl/ping; version check before switching, PEP 440 compare, database copy restored); real "not installed" message PROVEN |
| I1 (1.0) | Starts by itself at login | CHECKED (install.sh step 11 enables the unit; doctor checks it); not run for real |
| K28 | install.sh: 11 steps shown before running, sudo only in 2-3, AppArmor, venv from uv.lock, ACP hash, Window Calls, a11y + 2 shortcuts with old values, models by hash, rbw, log out, --remove | PROVEN as dry run only (never run for real, by rule); `bash -n` OK; shellcheck not installed |
| I6 | Tray: mode, mute, stop listening, stop looking, quit; orange while hands in use | CHECKED (menu model, state file, bus events, launch command); NOT PROVEN on screen: `gir1.2-ayatanaappindicator3-0.1` is not installed |
| A5 (tray part) | Tray shows when it looks; no "stop looking" in Careful | CHECKED (watch's `LookChanged` -> eye icon and "Looking at the screen now"; Careful greys out "stop looking") |

## P1: real first analysis (read-only)

```
$ JARVIS_HOME=/tmp/setup-home JARVIS_SUBSYSTEMS=setup,tray LANG=pt_BR.UTF-8 uv run jarvis
● Ligado.                                   (0.61 s)
$ uv run python - <<'EOF'   # protocol.call("setup", refresh=True) three times
run 1: analysis 0.059 s, round trip 0.064 s
run 2: analysis 0.044 s, round trip 0.047 s
run 3: analysis 0.042 s, round trip 0.045 s
system: Ubuntu 26.04 LTS GNOME 50.1 wayland | kernel 7.0.0-48-generic
hardware: 13th Gen Intel(R) Core(TM) i7-13620H 16 threads, 14.8 GB, GPU ['Intel (i915)']
language/keyboard/screens/scale: pt_BR ['br'] [('eDP-1', 1920, 1200, 1.0)] 1.0
accessibility (toolkit-accessibility): False
defaults: {'browser': 'firefox', 'editor': 'org.gnome.TextEditor', 'terminal': 'org.gnome.Ptyxis'}
folders: ['desktop', 'documents', 'downloads', 'music', 'pictures', 'videos']
projects found: 96
claude: {'installed': True, 'version': '2.1.353', 'version_ok': True, 'logged_in': True} MCP names: 9
audio: microphones 3 default: U*** Mono | outputs 5 default: U*** Estéreo digital (IEC958)
apps: 43 pinned: 6 most used (top 3): ['firefox', 'orca', 'google-chrome']
{'allowed': (39, ['Firefox', 'Orca', 'Spotify', 'Text Editor']), 'on_request': (1, ['Discord']),
 'blocked': (3, ['Bitwarden', 'Centro de Segurança', 'Passwords and Keys'])}
problems: []
first_run: True voice: Antonio
```

`$state/analysis.json` is written 0600. The default browser was a hidden "userapp-Firefox-…"
entry; it is resolved to the visible `firefox`. Terminal-only apps (btop, info) are left out.

## Screens, rendered headless (textual pilot, 80x24, real daemon + real analysis, fake policy)

```
$ PYTHONPATH=. JARVIS_HOME=/tmp/setup-home2 uv run python /tmp/setup-proof/daemon_fakepolicy.py &
$ uv run python /tmp/setup-proof/render.py pt
(setup over the socket: 0.080 s)

 Oi! Vou conhecer o seu PC. Esta análise não sai daqui.

   ✓ Ubuntu 26.04, GNOME 50, Wayland
   ✓ Claude Code conectado à sua conta
   ✗ Leitura de apps desligada: jarvis doctor liga
   ✓ Microfone pronto, voz do Antonio
   ✓ 43 apps encontrados

   Liberado              Firefox, Orca, Spotify e mais 36
   Só quando eu pedir    Discord
   Bloqueado             Bitwarden, Centro de Segurança, Passwords and Keys

   Modo       Cauteloso    [Equilibrado]    Autônomo

   Enter aceita tudo       A vê app por app      Esc deixa para depois
first run -> saved | apps.toml written by fake policy: True

 44 apps e 1 site. 1 espera a sua resposta.

   App                      Permissão                    Usado
 › figma                    Esperando você               agora
   Spotify                  Liberado                     agora
   Orca                     Liberado                     agora
   Google Chrome            Liberado                     agora
   Firefox                  Liberado                     hoje
   ...
   Bitwarden                Bloqueado                    há 7 dias
   ...
   Discord                  Só quando eu pedir

 ↑↓ escolhe      ←→ muda   / busca    Enter salva     Esc sai

(after "/disc", Enter, ←):
 › Discord                  Liberado *
apps -> 0 Salvei 1 mudança.
fake policy received: {"set": {"action": "set", "apps": {"discord": "allowed"}, "sites": {}, "first_run": false}}
```

The first Enter sent `apps set` with all 43 suggestions and `first_run: true`, then `mode`.
Esc sends nothing (unit test `test_esc_leaves_everything_for_later`).

## doctor and doctor --report (real daemon, real checks, no fix accepted)

```
$ uv run jarvis doctor < /dev/null
  ✓ Service and socket
  ✓ Ubuntu, GNOME e Wayland
  ✗ Leitura de apps (acessibilidade)
      A leitura de apps está desligada, então o Jarvis não lê nem usa os apps.
      Ligar agora? Depois, reabra o navegador.
  ✗ Extensão Window Calls
      A Window Calls não está instalada. Sem ela, o Jarvis não troca de janela.
      Rode o instalador de novo: packaging/install.sh
  ✗ Biblioteca do ícone na barra ... Instale: sudo apt install gir1.2-ayatanaappindicator3-0.1
  ✗ Programas do sistema (tmux, bubblewrap, parec)  Faltam: tmux, parec.
  ✓ Caixa de leitura dos comandos          (bwrap ran /usr/bin/true in an empty box)
  ✓ Claude Code 2.1.353
  ✗ Ligação com o Claude (adaptador do ACP 0.120.1) ... passo 5
  ✗ Modelos de voz ... passo 8
  ✓ Ligar no login                         (manual run: JARVIS_HOME is set)
  ✗ Atalhos do teclado (Super+J, Super+Shift+J) ... passo 7
  – policy: ainda não construído  (... other subsystems not started in this run)
$ uv run jarvis doctor --report
Relatório salvo em /tmp/setup-home/state/doctor-report-20261228-173033.txt
$ grep -c -i -E "$USER|/home/|@" <report>
0
```

The report holds system facts, subsystem states, every check and the last warning/error
log lines; it counts MCP servers and apps instead of naming them.

## Errors that say what and how (I8)

```
$ uv run jarvis apps          # policy not running in this proof
O que houve: A permissão de cada app: ainda não faz parte desta versão.
Como consertar: Atualize quando sair uma versão nova: jarvis update
$ uv run jarvis update        # this machine was not installed with install.sh
O que houve: O Jarvis não foi instalado pelo instalador, então não há o que atualizar aqui.
Como consertar: Instale com packaging/install.sh, ou, numa cópia do código, rode: git pull && uv sync
```

## install.sh --dry-run (HOME=/tmp/setup-dry-home; nothing created)

```
$ HOME=/tmp/setup-dry-home bash packaging/install.sh --dry-run --yes
[1/11] Check the system
  Found: ubuntu 26.04, ubuntu:GNOME, wayland, 14 GB of memory, 6 GB free
  Do you use Vaultwarden or Bitwarden for passwords (installs rbw)? [y/N] n (default)
[2/11] Install system packages (sudo)
    $ sudo apt-get install -y gir1.2-ayatanaappindicator3-0.1 tmux pulseaudio-utils
[3/11] AppArmor profile for the read-only box (sudo, Ubuntu 24.04 only)
  Not needed on Ubuntu 26.04.
[4/11] Python environment 0.1.0.dev0
    $ git clone --quiet <repo> ~/.local/share/linux-jarvis/src
    $ uv venv --quiet --allow-existing --system-site-packages --python /usr/bin/python3 .../versions/0.1.0.dev0/venv
    $ UV_PROJECT_ENVIRONMENT=.../venv uv sync --frozen --no-dev --no-editable --project .../src
    $ ln -sfn versions/0.1.0.dev0/venv ~/.local/share/linux-jarvis/venv
[5/11] Claude connection (ACP adapter 0.120.1)
  Claude Code 2.1.353 at ~/.local/bin/claude
    $ curl -fL ... claude-agent-acp-linux-x64.tar.gz
    $ sha256sum ...part  (must be 2822464cf5d98510b2e46c8dee2586e0947236dc78f5e28d3cd47ea698a2327f)
    $ write ~/.config/systemd/user/jarvis.service.d/claude.conf: Environment=CLAUDE_CODE_EXECUTABLE=...
[6/11] Window Calls extension
    $ gnome-extensions install --force .../window-calls.zip
    $ gsettings set org.gnome.shell enabled-extensions ['window-calls@domandoman.xyz']
[7/11] App reading and the two shortcuts
    $ remember TOOLKIT_ACCESSIBILITY in ~/.local/state/jarvis/install-saved.env
    $ gsettings set org.gnome.desktop.interface toolkit-accessibility true
    $ gsettings set ...custom-keybinding:/.../jarvis-talk/ binding <Super>j
    $ gsettings set ...custom-keybinding:/.../jarvis-stop/ binding <Super><Shift>j
[8/11] Voice models            (4 downloads, each "must be <sha256>")
[9/11] Password vault (rbw)    Skipped: no vault.
[10/11] Log out and back in    Log out at the end of the installation? [Y/n] y (default)
[11/11] Start at login and the first analysis
    $ install -m 0644 packaging/jarvis.service ~/.config/systemd/user/jarvis.service
    $ systemctl --user enable jarvis.service
    $ write .../first-run.sh and ~/.config/autostart/jarvis-first-run.desktop (run once, then removed)
    $ gnome-session-quit --logout
Done (dry run).

$ HOME=/tmp/setup-dry-home bash packaging/install.sh --remove --dry-run --yes
    $ systemctl --user disable --now jarvis.service
    $ rm -rf .../jarvis.service .../jarvis.service.d .../jarvis-first-run.desktop
    $ rm -rf ~/.local/share/linux-jarvis ~/.local/share/jarvis/acp ~/.local/share/jarvis/models
  Delete your memory and settings too? This cannot be undone. [y/N] n (default)
  Kept. Delete them later with: rm -rf ~/.config/jarvis ~/.local/share/jarvis ~/.local/state/jarvis
```

The ACP sha256 comes from the GitHub release API (`digest` of
`claude-agent-acp-linux-x64.tar.gz` v0.120.1); model hashes from
`docs/dev/libraries-desktop-audio.md`. shellcheck is not installed: only `bash -n` ran.

## Tests and checks

```
$ uv run pytest tests/unit/setup tests/test_import_boundaries.py tests/contract -q
84 passed
$ uv run ruff check / ruff format --check <setup paths>     All checks passed
$ uv run pyright <setup paths>                               0 errors
```

`tests/unit/setup/`: suggestions (13/13, 10 by category + 3 by name), analysis (fake HOME,
names-only MCPs, PipeWire parsing, terminal lists, fingerprint), doctor (fake probe, fixes,
report scrubbing), update (real git repos; success, rollback after 30 s, failed install,
no tty), screens (real daemon subprocess + fake policy, pilot), service (cache, doctor
over the socket, re-run after update), tray (menu, state, bus, orange timer), install.sh
(dry run: 11 steps, sudo only in 2-3, nothing created; remove asks).

## Fix pass (review findings)

| Finding | Result |
|---|---|
| Screens read a reply shape policy does not send | Fixed: both screens read `pending`/`message`/`changed`; the fake policy is gone, tests run the real policy |
| `jarvis setup` again replaced saved answers | Fixed: rows start from `apps list`, only differences are sent, `first_run` only while apps.toml is empty |
| Tray "Stop listening" always greyed out | Fixed: always enabled (`listen off` with nothing running is harmless); `listening` state removed |
| `doctor --report` copied free text | Fixed: log keeps time, level, logger, exception type; other subsystems' errors and details dropped; known app, MCP (Claude Code and the assistant's own file) and project names masked in their check names |
| Update depends on exact tag string; dev versions | Fixed: built package's version checked before switching; PEP 440 compare; pre-release tags not offered |
| Rollback ignores the migration's database copy | Fixed: service stopped, migrated file kept aside, the copy written since the switch put back; request to foundation for `migrate()` to refuse a newer schema |
| Fallback AppArmor profile unconfined | Fixed: renamed copy of Ubuntu's `bwrap-userns-restrict` (children stacked without capabilities); parses with `apparmor_parser -Q -K -S`; untested on 24.04 |
| Doctor Window Calls fix used `gnome-extensions enable` | Fixed: adds the uuid to `enabled-extensions` (refuses if the list cannot be read) and says to log out; the check says "on at next login" instead of "off, fixable" |
| Tray radio stays on a mode policy holds | Fixed: after a mode click the menu is rebuilt from the state file (idle callback). CHECKED only (no AppIndicator gir here) |
| Tray does not show looking; Careful | Fixed: `LookChanged` (from watch) -> eye icon + item; "stop looking" disabled in Careful |
| install.sh hardcoded venv path | Fixed: another install root gets `jarvis.service.d/venv.conf` with its own ExecStart (dry-run test); also `apparmor_parser -R` now runs before the profile file is deleted |
| Screens proven against a stand-in | Fixed: proof below with the real policy subsystem |

### Screens against the real daemon (policy + setup, nothing patched)

```
$ rm -rf /tmp/setup-home
$ JARVIS_HOME=/tmp/setup-home JARVIS_SUBSYSTEMS=policy,setup LANG=en_US.UTF-8 uv run jarvis </dev/null
● On. Mode Balanced, not watching.
$ JARVIS_HOME=/tmp/setup-home uv run python /tmp/setup-fix-proof/drive.py
--- first run, pristine = True
 Hi! I am going to get to know your PC. This analysis stays here.

   ✓ Ubuntu 26.04, GNOME 50, Wayland
   ✓ Claude Code connected to your account
   ✗ App reading off: jarvis doctor turns it on
   ✓ Microphone ready, Ryan's voice
   ✓ 43 apps found

   Allowed               Firefox, Orca, Spotify and 36 more
   Only when I ask       Discord
   Blocked               Bitwarden, Passwords and Keys, Security Center

   Mode       Careful    [Balanced]    Autonomous

   Enter accepts all       A app by app      Esc later
>>> Done: 39 allowed, 1 only when you ask, 3 blocked. Mode Balanced.
apps.toml answers: 43 mode: balanced confirming: []
--- re-run, pristine = False rows changed before any key: 0
re-run sent 1 change(s), first_run = False
>>> Saved 1 change.
apps.toml answers: 43 confirming: []
$ JARVIS_HOME=/tmp/setup-home uv run jarvis quit
```

The drive script presses Enter on the first-run screen, then opens the list again from the
saved answers (A), moves the first row one step tighter and presses Enter. Paths that
loosen (a looser mode, a looser app) would show a real notification on the user's desktop,
so they run in `tests/unit/setup/test_screens.py`: the same real policy subsystem in a
daemon subprocess, with `policy.ask.DesktopConfirmer` replaced by a journal nobody clicks.
They check that apps.toml does not change, one confirmation is asked, and the screen prints
"Click Allow on the notification to switch to Autonomous. Nothing changes until then
(60 s)." instead of "Mode Autonomous".

### doctor --report against this machine's names

```
$ JARVIS_HOME=/tmp/setup-home uv run jarvis doctor --report
Report saved to /tmp/setup-home/state/doctor-report-20261228-175212.txt
(scan with ~/.claude.json and the cached analysis)
user: False host: False home: False
MCP names in report: 0 of 9
app names in report: 1 of 43      <- "Files", matched by the fixed text "Missing model files"
project names in report: 0 of 50
```

### Checks after the fix pass

```
$ uv run pytest tests/unit/setup tests/test_import_boundaries.py tests/contract -q
94 passed
$ uv run ruff check / ruff format --check <setup paths>     All checks passed
$ uv run pyright <setup paths>                               0 errors
$ apparmor_parser -Q -K -S packaging/apparmor/jarvis-bwrap > /dev/null; echo $?
0
```

## Wave 3 follow-ups

| Item | Status | Evidence |
|---|---|---|
| `LookChanged` from `core.events` (requests/setup.md) | CHECKED | `tray/service.py` and `test_tray.py` import `core.events.LookChanged`; `test_service_follows_the_bus_and_writes_the_state`. Watch still posts its own `watch.events.LookChanged` (a different class) in its working copy, so the live icon misses looks until watch switches |
| Orange tray from `core.events.InputInUse`, no `RequestStep(tool="act")` guess | CHECKED | `test_hands_turn_orange_while_desktop_injects_input`: an `act` step alone leaves it grey; `InputInUse(True)` → orange, `False` → grey; `RequestDone` turns it off too. Desktop does not post the event yet, so not observable in a real run |
| Notification question channel for schedule and offer (core 9, capture 3, shell) | NOT DONE by setup (done by voice) | Voice shipped `audio/ask.py` and installs it in its `start` for `SCHEDULE`/`OFFER` (`VoiceAsk` for `VOICE`). Setup's parallel copy (desktop-notifier, 7 unit tests) was deleted so only one channel exists, and so the tray (which starts after voice) does not overwrite voice's channel |
| voice 12: `playerctl` package | CHECKED (dry run) | step 2 lists `... pulseaudio-utils playerctl`; never run for real (no sudo) |
| voice 13: model layout | PROVEN for the layout, CHECKED for the download | Real model files (research cache) laid out under the installer's places, then the installer's own `MODELS_VERIFY` snippet (voice's `models.verify`, sha256 per file): exit 0. Old top-level `hey_jarvis.onnx`: `✗ wakeword/hey_jarvis.onnx: missing`, exit 1. Download/extract/move: dry run only |
| voice 14: shortcuts install/restore via `audio.hotkeys` | PROVEN on an isolated GSettings | installer's `HOTKEYS_INSTALL`/`HOTKEYS_RESTORE` snippets under `dbus-run-session` with `GSETTINGS_BACKEND=keyfile`, `XDG_CONFIG_HOME=/tmp/setup-w3/xdg` (output below). The user's real list read after: `@as []` |
| voice 15: calibration step | NOT DONE | No real `CalibrationIO` exists (voice: "code only this wave") and setup may not open the mic. Proposal in requests/setup.md "To voice (K17)" |
| voice 16: echo-cancel fix in doctor | CHECKED, nothing to build | `jarvis doctor` asks "Fix now?" for each fixable check and the daemon routes it to the subsystem's `fix` (`tests/unit/test_daemon.py -k fix`: 1 passed). Voice's AEC check is fixable; setup has no echo line. Never run (it would load a PipeWire module) |

Setup's doctor now takes its model list from `audio.models.FILES` (required files), so its
"Voice models" line checks the same places voice loads.

### Shortcuts, isolated (`/tmp/setup-w3/hotkeys_proof.sh`)

```
$ env -u DBUS_SESSION_BUS_ADDRESS dbus-run-session -- /tmp/setup-w3/hotkeys_proof.sh
before:  ['.../custom-keybindings/custom0/']
after install: ['.../custom0/', '.../jarvis-talk/', '.../jarvis-stop/']
  jarvis-talk name = 'Jarvis: talk'
  jarvis-talk command = '/home/u/.local/bin/jarvis talk'
  jarvis-talk binding = '<Super>j'
  jarvis-stop name = 'Jarvis: stop'
  jarvis-stop command = '/home/u/.local/bin/jarvis stop'
  jarvis-stop binding = '<Super><Shift>j'
user adds custom1: ['.../custom0/', '.../jarvis-talk/', '.../jarvis-stop/', '.../custom1/']
after restore: ['.../custom0/', '.../custom1/']
  jarvis-talk command = ''
keyfile: keyfile
$ gsettings get org.gnome.settings-daemon.plugins.media-keys custom-keybindings   # real, read only
@as []
```

### Model layout with real files

```
$ ln -s <cache>/models/silero_vad.onnx      M/silero_vad.onnx
$ ln -s <cache>/models/hey_jarvis.onnx      M/wakeword/hey_jarvis.onnx
$ ln -s <cache>/sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8   M/parakeet-tdt-0.6b-v3-int8
$ ln -s <cache>/tts/vits-piper-pt_BR-faber-medium-int8       M/tts/vits-piper-pt_BR-faber-medium-int8
$ uv run python -c "$MODELS_VERIFY" M        # snippet cut from packaging/install.sh
exit=0
$ mv M/wakeword/hey_jarvis.onnx M/hey_jarvis.onnx; uv run python -c "$MODELS_VERIFY" M
  ✗ wakeword/hey_jarvis.onnx: missing
exit=1
```

The cache folder names are the archives' top folders, which step 8 moves into place.

### Installer dry run (excerpt)

```
[2/11] Install system packages (sudo)
  python3-gi gir1.2-atspi-2.0 gir1.2-ayatanaappindicator3-0.1 tmux bubblewrap pulseaudio-utils playerctl
[7/11] App reading and the two shortcuts
  <Super>j runs ~/.local/bin/jarvis talk; <Super><Shift>j runs ~/.local/bin/jarvis stop
    $ ~/.local/share/linux-jarvis/venv/bin/python -c import sys; from linux_jarvis.audio import hotkeys; hotkeys.install(exe=sys.argv[1]) ~/.local/bin/jarvis
[8/11] Voice models
    $ mv .../models/sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8 .../models/parakeet-tdt-0.6b-v3-int8
    $ mv .../models/vits-piper-pt_BR-faber-medium-int8 .../models/tts/vits-piper-pt_BR-faber-medium-int8
    $ ~/.local/share/linux-jarvis/venv/bin/python: linux_jarvis.audio.models.verify(.../models)
```

### Checks

```
$ uv run pytest -q tests/unit/setup tests/test_import_boundaries.py tests/contract
97 passed
$ uv run pytest -q tests/unit/test_daemon.py -k fix
1 passed
$ uv run ruff check / ruff format --check <setup paths>     All checks passed, 22 files already formatted
$ uv run pyright <setup paths>                               0 errors, 0 warnings
```

Missing on this machine (`command -v`): tmux, parec, rbw, gitleaks, espeak-ng, playerctl,
shellcheck. Nothing above needed them; the real package install is BLOCKED (needs:
`sudo apt install pulseaudio-utils playerctl`, and running the installer for real).
