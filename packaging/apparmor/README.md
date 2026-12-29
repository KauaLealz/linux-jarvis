# AppArmor profile (Ubuntu 24.04 only)

Ubuntu 24.04 restricts unprivileged user namespaces, which `bwrap` needs for the
read-only box of `run` (plan lines 2021-2040, installer step 3).

- `jarvis-bwrap`: a renamed copy of Ubuntu's own `bwrap-userns-restrict` (from apparmor
  5.0, with `abi <abi/4.0>`). bwrap may create user namespaces, and every program it starts
  is stacked with `jarvis_unpriv_bwrap`, which has no capabilities, so bwrap does not become
  a way around the restriction for other programs. The installer uses it only on 24.04,
  only when the restriction is on and no bwrap profile exists, and prefers Ubuntu's own
  `bwrap-userns-restrict` from `/usr/share/apparmor/extra-profiles` when it is there.
- Checked: `apparmor_parser -Q -K -S packaging/apparmor/jarvis-bwrap` compiles it (parser
  5.0 on 26.04, nothing loaded). Not yet loaded on a real 24.04 machine.
- Newer Ubuntu (24.10 and later) ships `/etc/apparmor.d/bwrap-userns-restrict`; nothing
  is installed there.

`jarvis doctor` checks the box for real: it runs `/usr/bin/true` inside an empty bubblewrap
box. Owner: setup (K28), with shell (K06) for the sandbox flags.
