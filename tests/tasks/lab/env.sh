# Source this inside the isolated lab, after tests/desktop/probe_headless_run.sh gave it its
# private XDG folders and before starting jarvis and the harness (docs/tasks.md):
#
#   . tests/tasks/lab/env.sh
#
# It sets up what the proof tasks need there, all under the lab's own folders:
# - TMUX_TMPDIR: the lab's tmux servers live in its runtime folder, never next to yours in /tmp;
# - PATH: tests/tasks/lab/bin first (the systemd-run stand-in: no systemd user manager here);
# - Firefox: its own profile, the lab's default browser, saving downloads in the lab's own
#   Downloads folder (user-dirs.dirs and the profile's browser.download.dir), never your
#   real ~/Downloads;
# - JARVIS_TASKS_LAB: the lab's folder; `tests.tasks run --notifications` refuses to run without it.

if [ "${WAYLAND_DISPLAY:-}" != "jarvis-test-0" ] || [ -z "${XDG_CONFIG_HOME:-}" ] \
  || [ "$XDG_CONFIG_HOME" = "$HOME/.config" ] || [ "${XDG_RUNTIME_DIR:-}" = "/run/user/$(id -u)" ]; then
  echo "tests/tasks/lab/env.sh: not inside the isolated lab (run it under tests/desktop/probe_headless_run.sh)" >&2
  return 1 2>/dev/null || exit 1
fi

_lab_bin=$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" && pwd)/bin
JARVIS_TASKS_LAB=$(dirname "$XDG_CONFIG_HOME")
export JARVIS_TASKS_LAB
export TMUX_TMPDIR="$XDG_RUNTIME_DIR"
export PATH="$_lab_bin:$PATH"

_lab_downloads="$JARVIS_TASKS_LAB/Downloads"
_lab_profile="$JARVIS_TASKS_LAB/firefox"
mkdir -p "$_lab_downloads" "$_lab_profile" "$XDG_CONFIG_HOME"
printf 'XDG_DOWNLOAD_DIR="%s"\n' "$_lab_downloads" > "$XDG_CONFIG_HOME/user-dirs.dirs"
cat > "$_lab_profile/user.js" <<EOF
user_pref("browser.download.dir", "$_lab_downloads");
user_pref("browser.download.folderList", 2);
user_pref("browser.download.useDownloadDir", true);
user_pref("termsofuse.bypassNotification", true);
user_pref("browser.aboutwelcome.enabled", false);
user_pref("trailhead.firstrun.didSeeAboutWelcome", true);
user_pref("datareporting.policy.dataSubmissionPolicyBypassNotification", true);
user_pref("browser.shell.checkDefaultBrowser", false);
user_pref("browser.startup.homepage_override.mstone", "ignore");
EOF
printf '[Default Applications]\nx-scheme-handler/http=firefox.desktop\nx-scheme-handler/https=firefox.desktop\ntext/html=firefox.desktop\n' \
  > "$XDG_CONFIG_HOME/mimeapps.list"
export XRE_PROFILE_PATH="$_lab_profile" XRE_PROFILE_LOCAL_PATH="$_lab_profile" MOZ_ENABLE_WAYLAND=1 GNOME_ACCESSIBILITY=1
unset _lab_bin _lab_downloads _lab_profile
