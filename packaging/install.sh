#!/usr/bin/env bash
# linux-jarvis installer (K28; plan 2734-2799). Run it from a source checkout:
#
#   packaging/install.sh             install (11 steps, each shown before it runs)
#   packaging/install.sh --dry-run   print every step and command, change nothing
#   packaging/install.sh --remove    remove the service, venv, models and settings it changed;
#                                    then ask before deleting memory and config
#
# Options: --yes (accept the defaults, no questions), --vaultwarden (also set up rbw).
# sudo is used only in steps 2 (apt) and 3 (AppArmor profile on Ubuntu 24.04), and in
# --remove only to delete that profile, after asking.
#
# Keep the names below in sync with src/linux_jarvis/brand.py.
set -euo pipefail

SLUG=jarvis
NAME=Jarvis
DIST=linux-jarvis
UNIT="$SLUG.service"

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
REPO=$(cd "$SCRIPT_DIR/.." && pwd)
DATA_HOME=${XDG_DATA_HOME:-$HOME/.local/share}
CONFIG_HOME=${XDG_CONFIG_HOME:-$HOME/.config}
STATE_HOME=${XDG_STATE_HOME:-$HOME/.local/state}
ROOT=${JARVIS_INSTALL_ROOT:-$DATA_HOME/$DIST}
DATA="$DATA_HOME/$SLUG"
CONFIG="$CONFIG_HOME/$SLUG"
STATE="$STATE_HOME/$SLUG"
SAVED="$STATE/install-saved.env"   # old values of every setting we change, for --remove
BIN="$HOME/.local/bin"
UNIT_DIR="$CONFIG_HOME/systemd/user"
AUTOSTART="$CONFIG_HOME/autostart/$SLUG-first-run.desktop"

PYTHON=/usr/bin/python3
# git and curl too: a fresh Ubuntu desktop ships neither (step 4 clones, every download uses curl).
APT_PACKAGES=(python3-gi gir1.2-atspi-2.0 gir1.2-ayatanaappindicator3-0.1 tmux bubblewrap pulseaudio-utils playerctl git curl)
APPARMOR_PROFILE="/etc/apparmor.d/$SLUG-bwrap"
CLAUDE_MIN=2.1.327
ACP_VERSION=0.120.1
WC_UUID=window-calls@domandoman.xyz
MEDIA_KEYS=org.gnome.settings-daemon.plugins.media-keys
KEY_BASE=/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings
KEY_TALK="$KEY_BASE/$SLUG-talk/"
KEY_STOP="$KEY_BASE/$SLUG-stop/"

UV_VERSION=0.12.0
case "$(uname -m)" in
  x86_64)
    ACP_ASSET=claude-agent-acp-linux-x64.tar.gz
    ACP_SHA256=2822464cf5d98510b2e46c8dee2586e0947236dc78f5e28d3cd47ea698a2327f
    UV_ASSET=uv-x86_64-unknown-linux-gnu
    UV_SHA256=eaf842262aa1c418d8ecc5605f02ee1ebfd369124fa48548e85f9481a47831a9 ;;
  aarch64)
    ACP_ASSET=claude-agent-acp-linux-arm64.tar.gz
    ACP_SHA256=f6df703241e91656c9283fe3acfed5fcbd9137d419cf3e939e3f500356915972
    UV_ASSET=uv-aarch64-unknown-linux-gnu
    UV_SHA256=2c5d6e3092cc5223b10ff403880cc75121bf64e84644e7a0c69f643b0d89ac95 ;;
  *) ACP_ASSET=""; ACP_SHA256=""; UV_ASSET=""; UV_SHA256="" ;;
esac
UV_URL="https://github.com/astral-sh/uv/releases/download/$UV_VERSION/$UV_ASSET.tar.gz"
ACP_URL="https://github.com/agentclientprotocol/claude-agent-acp/releases/download/v$ACP_VERSION/$ACP_ASSET"

# Models (step 8): place | url | sha256 | kind, where place is the path voice reads under
# $DATA/models (src/linux_jarvis/audio/models.py) and kind is "file" or "tar:<folder in the
# archive>". Hashes from docs/dev/libraries-desktop-audio.md.
SHERPA=https://github.com/k2-fsa/sherpa-onnx/releases/download
MODELS=(
  "silero_vad.onnx|$SHERPA/asr-models/silero_vad.onnx|9e2449e1087496d8d4caba907f23e0bd3f78d91fa552479bb9c23ac09cbb1fd6|file"
  "wakeword/hey_jarvis.onnx|https://github.com/livekit/livekit-wakeword/releases/download/v2.2.0/hey_jarvis.onnx|8b554c50809888ac14f67fa21acc3bd85e58f5678ee4f2be5d0041f9a2e62843|file"
  "parakeet-tdt-0.6b-v3-int8|$SHERPA/asr-models/sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8.tar.bz2|45894326b0394a80b928be7f80dad937e94275acd0ebbd8de356c95f4d539f9d|tar:sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8"
  "tts/vits-piper-pt_BR-faber-medium-int8|$SHERPA/tts-models/vits-piper-pt_BR-faber-medium-int8.tar.bz2|dbc8b1d7d729fd417ea78a350ed35696c928770ac93513d3f507bd4e88eee3fd|tar:vits-piper-pt_BR-faber-medium-int8"
)

DRY=0
YES=0
REMOVE=0
VAULT=""
for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY=1 ;;
    --yes|-y) YES=1 ;;
    --remove) REMOVE=1 ;;
    --vaultwarden) VAULT=1 ;;
    -h|--help) sed -n '2,13p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "Unknown option: $arg. See: $0 --help" >&2; exit 2 ;;
  esac
done

STEP=0
LOGOUT=0

# ------------------------------------------------------------------ helpers

bold() { printf '\033[1m%s\033[0m\n' "$*"; }
info() { printf '  %s\n' "$*"; }
warn() { printf '  ! %s\n' "$*"; }
die() {  # what happened + how to fix (I8)
  printf '\n  ✗ %s\n    How to fix: %s\n' "$1" "$2" >&2
  exit 1
}

step() {  # step N "title" "what it does": shown before anything runs
  STEP=$1
  echo
  bold "[$1/11] $2"
  [ -n "${3:-}" ] && info "$3"
  return 0
}

show() { printf '    $ %s\n' "$*"; }

run() {  # run a command (or only show it with --dry-run)
  show "$@"
  [ "$DRY" = 1 ] && return 0
  "$@"
}

run_sudo() {  # sudo is allowed only in steps 2 and 3 (plan 2756) and in --remove
  if [ "$REMOVE" != 1 ] && [ "$STEP" != 2 ] && [ "$STEP" != 3 ]; then
    die "Internal error: sudo asked for in step $STEP." "Report it; the installer must use sudo only in steps 2 and 3."
  fi
  show sudo "$@"
  [ "$DRY" = 1 ] && return 0
  sudo "$@"
}

ask() {  # ask "question" default(y|n) -> 0 for yes
  local default=$1 question=$2 reply hint="[Y/n]"
  [ "$default" = n ] && hint="[y/N]"
  if [ "$YES" = 1 ] || [ "$DRY" = 1 ] || [ ! -t 0 ]; then
    info "$question $hint ${default} (default)"
    [ "$default" = y ]
    return
  fi
  read -r -p "  $question $hint " reply || reply=""
  reply=${reply:-$default}
  case "${reply,,}" in y|yes|s|sim) return 0 ;; *) return 1 ;; esac
}

save_old() {  # save_old KEY VALUE: remember the first value only, so a re-run keeps the original
  [ "$DRY" = 1 ] && { show "remember $1 in $SAVED"; return 0; }
  mkdir -p "$STATE" && chmod 700 "$STATE"
  touch "$SAVED" && chmod 600 "$SAVED"
  grep -q "^$1=" "$SAVED" 2>/dev/null && return 0
  printf '%s=%q\n' "$1" "$2" >> "$SAVED"
}

download() {  # download URL DEST SHA256: refuses the file when the hash differs
  local url=$1 dest=$2 sum=$3
  run curl -fL --retry 3 --progress-bar -o "$dest.part" "$url"
  show "sha256sum $dest.part  (must be $sum)"
  [ "$DRY" = 1 ] && return 0
  local got
  got=$(sha256sum "$dest.part" | cut -d' ' -f1)
  if [ "$got" != "$sum" ]; then
    rm -f "$dest.part"
    die "The download of $(basename "$dest") does not match its hash (got $got)." \
        "Try again later; if it keeps failing, the file changed upstream: report it."
  fi
  mv "$dest.part" "$dest"
}

# Python run in the installed venv (step 4), so the installer and the daemon share one
# definition of the shortcuts (audio/hotkeys.py) and of the model files (audio/models.py).
HOTKEYS_INSTALL='import sys; from linux_jarvis.audio import hotkeys; hotkeys.install(exe=sys.argv[1])'
HOTKEYS_RESTORE='from linux_jarvis.audio import hotkeys; hotkeys.restore()'
MODELS_VERIFY='import sys
from pathlib import Path
from linux_jarvis.audio import models
bad = models.missing_required(models.verify(Path(sys.argv[1])))
for c in bad:
    print(f"  ✗ {c.file.path}: {c.problem}", file=sys.stderr)
sys.exit(1 if bad else 0)'

version_ge() { [ "$(printf '%s\n%s\n' "$2" "$1" | sort -V | head -n1)" = "$2" ]; }

os_field() { (. /etc/os-release && eval "printf '%s' \"\${$1:-}\""); }

gnome_major() { gnome-shell --version 2>/dev/null | grep -oE '[0-9]+' | head -n1; }

project_version() { grep -m1 -E '^version *= *"' "$REPO/pyproject.toml" | cut -d'"' -f2; }

strv_add() {  # strv_add "['a', 'b']" c -> "['a', 'b', 'c']" (GVariant string arrays)
  "$PYTHON" -c 'import ast,sys; v=sys.argv[1].replace("@as ",""); l=ast.literal_eval(v) if v.strip() else []
x=sys.argv[2]; l=l+[x] if x not in l else l; print(repr(l))' "$1" "$2"
}

strv_del() {
  "$PYTHON" -c 'import ast,sys; v=sys.argv[1].replace("@as ",""); l=ast.literal_eval(v) if v.strip() else []
print(repr([i for i in l if i != sys.argv[2]]))' "$1" "$2"
}

# ------------------------------------------------------------------ install steps

step1_check() {
  step 1 "Check the system" "Ubuntu 24.04 or newer, GNOME on Wayland, 8 GB of memory and 2 GB free."
  local id version desktop session mem_kb free_kb
  id=$(os_field ID); version=$(os_field VERSION_ID)
  desktop=${XDG_CURRENT_DESKTOP:-}; session=${XDG_SESSION_TYPE:-}
  mem_kb=$(awk '/^MemTotal:/ {print $2}' /proc/meminfo)
  free_kb=$(df -Pk "$HOME" | awk 'NR==2 {print $4}')
  info "Found: ${id:-?} ${version:-?}, ${desktop:-no desktop}, ${session:-no session}, $((mem_kb / 1024 / 1024)) GB of memory, $((free_kb / 1024 / 1024)) GB free"
  [ "$id" = ubuntu ] && version_ge "$version" 24.04 \
    || die "$NAME needs Ubuntu 24.04 or newer (found ${id:-?} ${version:-?})." "Install it on Ubuntu 24.04 or newer."
  [[ "${desktop,,}" == *gnome* ]] \
    || die "$NAME needs the GNOME desktop (found ${desktop:-none})." "Log in to the \"Ubuntu\" session and run this again."
  [ "$session" = wayland ] \
    || die "$NAME needs a Wayland session (found ${session:-none})." "On the login screen, pick \"Ubuntu\" (not \"on Xorg\") and run this again."
  # 8 GB machines report about 7.6 GiB after the firmware and the GPU take their share.
  [ "$mem_kb" -ge $((7 * 1024 * 1024)) ] \
    || die "$NAME needs 8 GB of memory (found $((mem_kb / 1024)) MB)." "Use a computer with 8 GB or more."
  [ "$free_kb" -ge $((2 * 1024 * 1024)) ] \
    || die "$NAME needs 2 GB free in $DATA_HOME (found $((free_kb / 1024)) MB)." "Free some space and run this again."
  # Only what every Ubuntu desktop ships; git and curl come in step 2, uv in step 4, Claude Code in step 5.
  for cmd in sha256sum tar gsettings gnome-extensions systemctl; do
    command -v "$cmd" >/dev/null || die "$cmd is missing." "Install it: sudo apt install $cmd"
  done
  if [ -z "$VAULT" ]; then
    if ask n "Do you use Vaultwarden or Bitwarden for passwords (installs rbw)?"; then VAULT=1; else VAULT=0; fi
  fi
}

step2_apt() {
  local missing=() pkg
  local wanted=("${APT_PACKAGES[@]}")
  [ "$VAULT" = 1 ] && wanted+=(rbw)
  for pkg in "${wanted[@]}"; do
    dpkg-query -W -f='${Status}' "$pkg" 2>/dev/null | grep -q "install ok installed" || missing+=("$pkg")
  done
  step 2 "Install system packages (sudo)" "${wanted[*]}"
  if [ ${#missing[@]} -eq 0 ]; then
    info "Already installed."
    return 0
  fi
  run_sudo apt-get update -qq  # a fresh system may have never read the package lists
  run_sudo apt-get install -y "${missing[@]}"
}

step3_apparmor() {
  step 3 "AppArmor profile for the read-only box (sudo, Ubuntu 24.04 only)" \
    "Ubuntu 24.04 blocks the user namespaces bubblewrap needs unless a profile allows them. The profile lets bubblewrap make them and takes every capability from what it starts, like Ubuntu's own bwrap-userns-restrict."
  local version restrict
  version=$(os_field VERSION_ID)
  restrict=$(cat /proc/sys/kernel/apparmor_restrict_unprivileged_userns 2>/dev/null || echo 0)
  if [ "$version" != 24.04 ]; then
    info "Not needed on Ubuntu $version."
    return 0
  fi
  if [ "$restrict" != 1 ] || [ -e /etc/apparmor.d/bwrap-userns-restrict ] || [ -e "$APPARMOR_PROFILE" ]; then
    info "Already allowed."
    return 0
  fi
  local source="$SCRIPT_DIR/apparmor/$SLUG-bwrap"
  # Prefer Ubuntu's own profile when the apparmor package ships it as an extra.
  [ -e /usr/share/apparmor/extra-profiles/bwrap-userns-restrict ] && source=/usr/share/apparmor/extra-profiles/bwrap-userns-restrict
  run_sudo install -m 0644 "$source" "$APPARMOR_PROFILE"
  run_sudo apparmor_parser -r "$APPARMOR_PROFILE"
  save_old APPARMOR_INSTALLED 1
}

step4_venv() {
  local version
  version=$(project_version)
  local dir="$ROOT/versions/$version"
  step 4 "Python environment $version" "A venv that sees Ubuntu's PyGObject, with the exact versions of uv.lock, in $ROOT."
  local source
  source=$(git -C "$REPO" remote get-url origin 2>/dev/null || echo "$REPO")
  run mkdir -p "$dir/src" "$BIN"
  ensure_uv
  if [ -d "$ROOT/src/.git" ]; then
    run git -C "$ROOT/src" fetch --quiet --tags origin
  else
    run git clone --quiet "$REPO" "$ROOT/src"
    if [ "$source" != "$REPO" ]; then run git -C "$ROOT/src" remote set-url origin "$source"; fi
  fi
  show "git -C $REPO archive HEAD | tar -x -C $dir/src"
  [ "$DRY" = 1 ] || git -C "$REPO" archive HEAD | tar -x -C "$dir/src"
  run uv venv --quiet --allow-existing --system-site-packages --python "$PYTHON" "$dir/venv"
  show "UV_PROJECT_ENVIRONMENT=$dir/venv uv sync --frozen --no-dev --no-editable --project $dir/src"
  [ "$DRY" = 1 ] || UV_PROJECT_ENVIRONMENT="$dir/venv" uv sync --quiet --frozen --no-dev --no-editable --project "$dir/src"
  run "$dir/venv/bin/python" -c "import linux_jarvis.daemon"
  run ln -sfn "versions/$version/venv" "$ROOT/venv"
  run ln -sfn "$ROOT/venv/bin/$SLUG" "$BIN/$SLUG"
  show "write $ROOT/install.json (version $version, source $source)"
  [ "$DRY" = 1 ] || printf '{"version": "%s", "source": "%s", "installed": %s}\n' "$version" "$source" "$(date +%s)" > "$ROOT/install.json"
}

ensure_uv() {  # uv on PATH, or the pinned release in $ROOT/bin (checked by its hash)
  if command -v uv >/dev/null; then
    info "uv $(uv --version 2>/dev/null | cut -d' ' -f2) at $(command -v uv)"
    return 0
  fi
  [ -n "$UV_ASSET" ] || die "There is no uv for $(uname -m)." "Use an x86_64 or arm64 computer."
  info "uv is missing: installing uv $UV_VERSION in $ROOT/bin"
  run mkdir -p "$ROOT/bin"
  download "$UV_URL" "$ROOT/bin/uv.tar.gz" "$UV_SHA256"
  run tar -xzf "$ROOT/bin/uv.tar.gz" -C "$ROOT/bin" --strip-components=1 "$UV_ASSET/uv"
  run rm -f "$ROOT/bin/uv.tar.gz"
  export PATH="$ROOT/bin:$PATH"
}

step5_acp() {
  step 5 "Claude connection (ACP adapter $ACP_VERSION)" \
    "Ready-made binary, no Node.js. It uses the Claude Code you already have ($CLAUDE_MIN or newer)."
  [ -n "$ACP_ASSET" ] || die "There is no ACP adapter for $(uname -m)." "Use an x86_64 or arm64 computer."
  local claude version
  claude=$(command -v claude || true)
  [ -z "$claude" ] && [ -x "$HOME/.local/bin/claude" ] && claude="$HOME/.local/bin/claude"
  if [ -z "$claude" ]; then
    info "Claude Code is missing: installing it with Anthropic's installer (claude.ai/install.sh)."
    show "curl -fsSL https://claude.ai/install.sh | bash"
    if [ "$DRY" = 1 ]; then
      claude="$HOME/.local/bin/claude"
    else
      curl -fsSL https://claude.ai/install.sh | bash \
        || die "Claude Code could not be installed." "Check the internet connection and run this again."
      claude=$(command -v claude || echo "$HOME/.local/bin/claude")
      [ -x "$claude" ] || die "Claude Code was not found after its installer." "Run: curl -fsSL https://claude.ai/install.sh | bash"
    fi
  fi
  version=$("$claude" --version 2>/dev/null | grep -oE '[0-9]+(\.[0-9]+)+' | head -n1 || true)
  [ "$DRY" = 1 ] && version=${version:-$CLAUDE_MIN}  # --dry-run installs nothing to ask
  version_ge "${version:-0}" "$CLAUDE_MIN" \
    || die "Claude Code ${version:-?} is older than $CLAUDE_MIN." "Update it: claude update"
  info "Claude Code $version at $claude"
  # The daemon uses your Claude plan: sign in now when Claude Code is not signed in.
  if [ "$DRY" = 0 ] && ! "$claude" auth status 2>/dev/null | grep -q '"loggedIn": true'; then
    info "Claude Code is not signed in: a browser opens to sign in with your Claude account."
    "$claude" auth login || die "Claude Code is not signed in." "Run: claude auth login, then run this again."
  fi
  local tmp="$DATA/acp/$ACP_ASSET"
  if [ -x "$DATA/acp/claude-agent-acp" ] && [ "$("$DATA/acp/claude-agent-acp" --version 2>/dev/null)" = "$ACP_VERSION" ]; then
    info "Adapter $ACP_VERSION already installed."
  else
    run mkdir -p "$DATA/acp"
    download "$ACP_URL" "$tmp" "$ACP_SHA256"
    run tar -xzf "$tmp" -C "$DATA/acp"
    run rm -f "$tmp"
  fi
  run mkdir -p "$UNIT_DIR/$UNIT.d"
  show "write $UNIT_DIR/$UNIT.d/claude.conf: Environment=CLAUDE_CODE_EXECUTABLE=$claude"
  [ "$DRY" = 1 ] || printf '[Service]\nEnvironment=CLAUDE_CODE_EXECUTABLE=%s\n' "$claude" > "$UNIT_DIR/$UNIT.d/claude.conf"
}

step6_window_calls() {
  step 6 "Window Calls extension" "From extensions.gnome.org; it lets $NAME find and switch windows."
  if gnome-extensions info "$WC_UUID" >/dev/null 2>&1; then
    info "Already installed."
  else
    local major url zip="$DATA/window-calls.zip"
    major=$(gnome_major)
    info "GNOME $major"
    show "curl https://extensions.gnome.org/extension-info/?uuid=$WC_UUID&shell_version=$major  (find the download)"
    if [ "$DRY" = 1 ]; then
      url="https://extensions.gnome.org/download-extension/$WC_UUID.shell-extension.zip?shell_version=$major"
    else
      url=$(curl -fsSL "https://extensions.gnome.org/extension-info/?uuid=$WC_UUID&shell_version=$major" \
        | "$PYTHON" -c 'import json,sys; print("https://extensions.gnome.org" + json.load(sys.stdin)["download_url"])') \
        || die "Window Calls has no version for GNOME $major yet." "Run this again later; $NAME works without it, but cannot switch windows."
    fi
    run mkdir -p "$DATA"
    run curl -fsSL -o "$zip" "$url"
    run gnome-extensions install --force "$zip"
    run rm -f "$zip"
    save_old WC_INSTALLED 1
  fi
  local enabled
  enabled=$(gsettings get org.gnome.shell enabled-extensions)
  if [[ "$enabled" != *"$WC_UUID"* ]]; then
    save_old ENABLED_EXTENSIONS "$enabled"
    # On Wayland the shell loads new extensions at the next login (step 10).
    run gsettings set org.gnome.shell enabled-extensions "$(strv_add "$enabled" "$WC_UUID")"
  fi
}

step7_settings() {
  step 7 "App reading and the two shortcuts" \
    "Turns on toolkit-accessibility; Super+J listens, Super+Shift+J stops. Old values are kept for --remove."
  save_old TOOLKIT_ACCESSIBILITY "$(gsettings get org.gnome.desktop.interface toolkit-accessibility)"
  run gsettings set org.gnome.desktop.interface toolkit-accessibility true
  # Voice's own code adds the two GNOME custom shortcuts and keeps every other one.
  info "<Super>j runs $BIN/$SLUG talk; <Super><Shift>j runs $BIN/$SLUG stop"
  run "$ROOT/venv/bin/python" -c "$HOTKEYS_INSTALL" "$BIN/$SLUG"
}

step8_models() {
  step 8 "Voice models" "Speech detection, the wake word, speech-to-text and the local voice; about 530 MB, each checked by hash."
  local models="$DATA/models" entry place url sum kind folder
  run mkdir -p "$models"
  for entry in "${MODELS[@]}"; do
    IFS='|' read -r place url sum kind <<<"$entry"
    if [ "$kind" = file ]; then
      if [ -f "$models/$place" ] && [ "$(sha256sum "$models/$place" | cut -d' ' -f1)" = "$sum" ]; then
        info "$place: already here."
        continue
      fi
      run mkdir -p "$(dirname "$models/$place")"
      download "$url" "$models/$place" "$sum"
    else
      if [ -d "$models/$place" ]; then
        info "$place: already here."
        continue
      fi
      folder=${kind#tar:}
      download "$url" "$models/$folder.tar.bz2" "$sum"
      run rm -rf "$models/$folder"  # half-extracted by an earlier run
      run tar -xjf "$models/$folder.tar.bz2" -C "$models"
      run mkdir -p "$(dirname "$models/$place")"
      run mv "$models/$folder" "$models/$place"
      run rm -f "$models/$folder.tar.bz2"
    fi
  done
  # Every file voice loads, by its own sha256 list: the archive hash alone does not catch a
  # file in the wrong place.
  show "$ROOT/venv/bin/python: linux_jarvis.audio.models.verify($models)"
  [ "$DRY" = 1 ] || "$ROOT/venv/bin/python" -c "$MODELS_VERIFY" "$models" \
    || die "Some voice model files are missing or changed (listed above)." "Delete the folder and run the installer again: rm -rf $models; packaging/install.sh"
}

step9_rbw() {
  step 9 "Password vault (rbw)" "Only if you use Vaultwarden or Bitwarden."
  if [ "$VAULT" != 1 ]; then
    info "Skipped: no vault."
    return 0
  fi
  command -v rbw >/dev/null || [ "$DRY" = 1 ] || die "rbw is missing after step 2." "Install it: sudo apt install rbw"
  local url="" email=""
  if [ "$YES" = 1 ] || [ "$DRY" = 1 ] || [ ! -t 0 ]; then
    info "Set it up later: rbw config set base_url <your server>; rbw config set email <your e-mail>; rbw login"
    return 0
  fi
  read -r -p "  Vaultwarden address (empty for bitwarden.com): " url || true
  read -r -p "  Your vault e-mail: " email || true
  if [ -n "$url" ]; then run rbw config set base_url "$url"; fi
  if [ -n "$email" ]; then run rbw config set email "$email"; fi
  info "Sign in when you want: rbw login (the master password is typed by you, never by $NAME)."
}

step10_logout() {
  step 10 "Log out and back in" "On Wayland, Window Calls only loads at login, and browsers come back readable."
  if ask y "Log out at the end of the installation?"; then LOGOUT=1; fi
}

step11_service() {
  step 11 "Start at login and the first analysis" \
    "The service starts at every login; next time, a terminal opens with the first analysis."
  run mkdir -p "$UNIT_DIR" "$(dirname "$AUTOSTART")"
  run install -m 0644 "$SCRIPT_DIR/$SLUG.service" "$UNIT_DIR/$UNIT"
  # The unit runs %h/.local/share/linux-jarvis/venv; another install root needs its own ExecStart.
  if [ "$ROOT" != "$HOME/.local/share/$DIST" ]; then
    run mkdir -p "$UNIT_DIR/$UNIT.d"
    show "write $UNIT_DIR/$UNIT.d/venv.conf: ExecStart=\"$ROOT/venv/bin/python\" -m linux_jarvis.daemon"
    [ "$DRY" = 1 ] || printf '[Service]\nExecStart=\nExecStart="%s/venv/bin/python" -m linux_jarvis.daemon\n' "$ROOT" \
      > "$UNIT_DIR/$UNIT.d/venv.conf"
  fi
  run systemctl --user daemon-reload
  run systemctl --user enable "$UNIT"
  local first="$ROOT/first-run.sh"
  show "write $first and $AUTOSTART (run once, then removed)"
  if [ "$DRY" = 0 ]; then
    cat > "$first" <<EOF
#!/bin/sh
# One-shot: opens the first analysis after the installer's log out, then removes itself.
rm -f "$AUTOSTART"
if command -v xdg-terminal-exec >/dev/null; then exec xdg-terminal-exec "$BIN/$SLUG" setup; fi
if command -v ptyxis >/dev/null; then exec ptyxis -- "$BIN/$SLUG" setup; fi
exec gnome-terminal -- "$BIN/$SLUG" setup
EOF
    chmod 700 "$first"
    printf '[Desktop Entry]\nType=Application\nName=%s first analysis\nExec=%s\nNoDisplay=true\nX-GNOME-Autostart-Delay=5\n' \
      "$NAME" "$first" > "$AUTOSTART"
  fi
  if [ "$LOGOUT" = 1 ]; then
    run gnome-session-quit --logout
  else
    info "Log out and back in when you are ready; the first analysis opens by itself."
  fi
}

install_all() {
  bold "$NAME installer$([ "$DRY" = 1 ] && echo ' (dry run: nothing changes)')"
  info "Source: $REPO"
  info "Steps: check, packages (sudo), AppArmor (sudo, 24.04), venv, Claude connection, Window Calls,"
  info "       app reading and shortcuts, models, vault, log out, start at login."
  step1_check
  step2_apt
  step3_apparmor
  step4_venv
  step5_acp
  step6_window_calls
  step7_settings
  step8_models
  step9_rbw
  step10_logout
  step11_service
  echo
  bold "Done$([ "$DRY" = 1 ] && echo ' (dry run)')."
}

# ------------------------------------------------------------------ remove

saved() {  # saved KEY -> the value saved at install time, empty when none
  [ -f "$SAVED" ] || return 0
  (
    # shellcheck disable=SC1090
    . "$SAVED"
    eval "printf '%s' \"\${$1:-}\""
  )
}

remove_all() {
  bold "Remove $NAME$([ "$DRY" = 1 ] && echo ' (dry run: nothing changes)')"
  STEP=r
  echo; bold "Service"
  run systemctl --user disable --now "$UNIT" || true
  run systemctl --user stop "$SLUG-tray.service" || true
  run rm -rf "$UNIT_DIR/$UNIT" "$UNIT_DIR/$UNIT.d" "$AUTOSTART"
  run systemctl --user daemon-reload || true

  echo; bold "Settings it changed"
  local old
  old=$(saved TOOLKIT_ACCESSIBILITY)
  if [ -n "$old" ]; then run gsettings set org.gnome.desktop.interface toolkit-accessibility "$old"; fi
  # Only Jarvis's two shortcuts go; shortcuts you added after installing stay.
  if [ -x "$ROOT/venv/bin/python" ]; then
    run "$ROOT/venv/bin/python" -c "$HOTKEYS_RESTORE"
  else  # the venv is already gone: the same removal in shell
    local list
    list=$(gsettings get "$MEDIA_KEYS" custom-keybindings)
    if [[ "$list" == *"$KEY_TALK"* || "$list" == *"$KEY_STOP"* ]]; then
      run gsettings set "$MEDIA_KEYS" custom-keybindings "$(strv_del "$(strv_del "$list" "$KEY_TALK")" "$KEY_STOP")"
    fi
    run dconf reset -f "$KEY_TALK"
    run dconf reset -f "$KEY_STOP"
  fi
  local enabled
  enabled=$(gsettings get org.gnome.shell enabled-extensions)
  if [[ "$enabled" == *"$WC_UUID"* ]] && [ -n "$(saved ENABLED_EXTENSIONS)$(saved WC_INSTALLED)" ]; then
    run gsettings set org.gnome.shell enabled-extensions "$(strv_del "$enabled" "$WC_UUID")"
  fi
  if [ "$(saved WC_INSTALLED)" = 1 ]; then run gnome-extensions uninstall "$WC_UUID"; fi

  echo; bold "Program, venv, adapter and models"
  run rm -rf "$ROOT" "$DATA/acp" "$DATA/models"
  if [ -L "$BIN/$SLUG" ]; then run rm -f "$BIN/$SLUG"; fi
  if [ "$(saved APPARMOR_INSTALLED)" = 1 ] && ask y "Remove the AppArmor profile $APPARMOR_PROFILE (needs sudo)?"; then
    run_sudo apparmor_parser -R "$APPARMOR_PROFILE" || true  # unload needs the file: before rm
    run_sudo rm -f "$APPARMOR_PROFILE"
  fi

  echo; bold "Memory and settings"
  info "$CONFIG (settings, app permissions, rules)"
  info "$DATA (memory, recipes, reminders)"
  info "$STATE (logs, undo copies)"
  if ask n "Delete your memory and settings too? This cannot be undone."; then
    run rm -rf "$CONFIG" "$DATA" "$STATE"
  else
    run rm -f "$SAVED"  # the installer's own notes go; your files stay
    info "Kept. Delete them later with: rm -rf $CONFIG $DATA $STATE"
  fi
  info "System packages stay (other programs may use them): ${APT_PACKAGES[*]} rbw"
  echo
  bold "Removed$([ "$DRY" = 1 ] && echo ' (dry run)')."
}

if [ "$REMOVE" = 1 ]; then
  remove_all
else
  install_all
fi
