#!/bin/bash
# Isolated headless GNOME Shell: private D-Bus, private runtime/config/data dirs, in-memory GSettings.
set -u
H=${PROBE_HOME:-/tmp/ibv-headless/home}
rm -rf "$H"; mkdir -p "$H"/{run,config,data,cache,state}; chmod 700 "$H/run"
unset DISPLAY WAYLAND_DISPLAY DBUS_SESSION_BUS_ADDRESS AT_SPI_BUS_ADDRESS PULSE_SERVER PIPEWIRE_REMOTE SESSION_MANAGER GNOME_SETUP_DISPLAY XDG_SESSION_TYPE XDG_CURRENT_DESKTOP XDG_SESSION_DESKTOP
export XDG_RUNTIME_DIR="$H/run" XDG_CONFIG_HOME="$H/config" XDG_DATA_HOME="$H/data" XDG_CACHE_HOME="$H/cache" XDG_STATE_HOME="$H/state"
export GSETTINGS_BACKEND=${GSB:-memory} NO_AT_BRIDGE=0 GTK_A11Y=atspi
# empty private bus standing in for the system bus: no logind/GDM/NetworkManager reachable
dbus-daemon --session --address=unix:path=$H/run/sysbus --nofork --nopidfile >/dev/null 2>&1 & SYSBUS=$!
for i in $(seq 1 50); do [ -S $H/run/sysbus ] && break; sleep 0.05; done
export DBUS_SYSTEM_BUS_ADDRESS=unix:path=$H/run/sysbus
trap 'kill $SYSBUS 2>/dev/null' EXIT
dbus-run-session -- bash -c '
  gnome-shell --headless --wayland --no-x11 --wayland-display=jarvis-test-0 --virtual-monitor 1280x800 > '"$H"'/shell.log 2>&1 &
  SHELL_PID=$!
  for i in $(seq 1 100); do [ -S "$XDG_RUNTIME_DIR/jarvis-test-0" ] && break; sleep 0.1; done
  echo "socket after $((i*100))ms"; export WAYLAND_DISPLAY=jarvis-test-0
  echo "$DBUS_SESSION_BUS_ADDRESS" > '"$H"'/bus
  "$@"
  kill $SHELL_PID; wait $SHELL_PID 2>/dev/null
' bash "$@"
