#!/usr/bin/env bash
# linux-jarvis in one line, on a fresh Ubuntu (it needs only wget and bash, both preinstalled):
#
#   wget -qO- https://raw.githubusercontent.com/KauaLealz/linux-jarvis/main/packaging/get.sh | bash
#
# It installs git, puts the code where the installer keeps it and runs packaging/install.sh,
# which installs everything else. Options go to the installer: ... | bash -s -- --dry-run
set -euo pipefail

main() {  # a function, so a cut download runs nothing
  local repo=${JARVIS_REPO:-https://github.com/KauaLealz/linux-jarvis.git}
  local root=${JARVIS_INSTALL_ROOT:-${XDG_DATA_HOME:-$HOME/.local/share}/linux-jarvis}
  if ! command -v git >/dev/null; then
    echo "Installing git (sudo asks for your password):"
    sudo apt-get update -qq && sudo apt-get install -y -qq git
  fi
  if [ -d "$root/src/.git" ]; then
    git -C "$root/src" pull --quiet --ff-only
  else
    mkdir -p "$root"
    git clone --quiet "$repo" "$root/src"
  fi
  # Piped into bash, stdin is this script: the installer's questions read the terminal.
  if { : </dev/tty; } 2>/dev/null; then
    exec bash "$root/src/packaging/install.sh" "$@" </dev/tty
  fi
  exec bash "$root/src/packaging/install.sh" "$@"
}

main "$@"
