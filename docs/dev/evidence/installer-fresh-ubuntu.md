# Installer on a fresh Ubuntu: nothing to install by hand (2026-12-29)

Goal: `wget -qO- …/packaging/get.sh | bash` on a fresh Ubuntu brings everything the daemon
needs. Before, step 1 stopped when uv, curl or git were missing, and step 5 stopped
when Claude Code was missing.

## What changed

- `packaging/get.sh` (new): needs only wget and bash. It installs git, clones into
  `~/.local/share/linux-jarvis/src` and runs `install.sh` with the terminal as input.
- Step 1 checks only what Ubuntu ships (sha256sum, tar, gsettings, gnome-extensions, systemctl).
- Step 2 adds `git curl` and runs `apt-get update` before installing.
- Step 4 gets uv 0.12.0 from its GitHub release (sha256 checked) into `<root>/bin` when uv is missing;
  `jarvis update` uses that uv when none is on PATH.
- Step 5 installs Claude Code with `claude.ai/install.sh` when missing, then runs
  `claude auth login` when `claude auth status` is not signed in.

## Proof: throwaway docker containers `ubuntu:24.04` and `ubuntu:26.04`

The containers were removed afterwards. Container-only stand-ins (a desktop has these):
`wget sudo ca-certificates`, a user `ubuntu` with sudo, stubs for
`gsettings gnome-extensions systemctl`, and on 24.04 `/etc/apparmor.d` plus a stub
`apparmor_parser` (the container has no AppArmor package).

Before: `missing: git, curl, uv, claude, tmux, bwrap` on both.

Command (code from a local snapshot of this change):

```sh
cat /proof/src/packaging/get.sh | JARVIS_REPO=file:///proof/repo.git bash -s -- --yes
```

Result on both: steps 1-5 ran. Step 2 installed git, curl, tmux, bubblewrap,
pulseaudio-utils, playerctl, PyGObject and Atspi. Step 4 printed "uv is missing:
installing uv 0.12.0", and step 5 printed "Claude Code is missing: installing it…". The
run then stopped where a person must act: "Claude Code is not signed in: a browser opens
to sign in…" with the sign-in link.

```
Ubuntu 24.04.5 LTS: git curl tmux bwrap pactl playerctl present; uv 0.12.0;
  2.1.358 (Claude Code); daemon import ok, Atspi ok 3.12.3
Ubuntu 26.04.1 LTS: same; daemon import ok 3.14.4; Atspi ok
```

Not proven here: steps 6-11 (Window Calls, GNOME settings, models, service). They need a
real GNOME session; the dry-run tests cover them, and the earlier desktop runs exercised them.
