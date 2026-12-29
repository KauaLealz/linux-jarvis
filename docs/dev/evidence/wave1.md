# Wave 1 evidence: foundation (K02)

Run on 2026-12-28, Ubuntu 26.04, GNOME 50 Wayland, Python 3.14.4, uv 0.12.0.
Real channel: the daemon ran from the venv as a plain background process (not systemd),
with `JARVIS_HOME` set to a scratch directory, so nothing touched the user's real config.
No subsystem module exists yet, so every row reads "not built yet". Shell locale is pt_BR,
so the CLI answered in Portuguese. User name and process ids are masked.

## Gate

```
$ uv run ruff check
All checks passed!
$ uv run ruff format --check
91 files already formatted
$ uv run pyright
0 errors, 0 warnings, 0 informations
$ uv run pytest -q
158 passed in 2.37s
$ uv export --no-hashes --no-emit-project > req.txt && uv run pip-audit -r req.txt --no-deps --disable-pip
No known vulnerabilities found
```

Every runtime library imports on Python 3.14 (checked one by one, including
`gi.require_version("Atspi", "2.0")`). The tool schema of the 11 tools is 4680 characters
(budget 5000), checked by `tests/contract/test_tool_schema.py`.

## Daemon and CLI

```
$ uv run jarvis            # jarvisd not running yet: starts it in the background
● Ligado.
elapsed 0.50 s

$ pgrep -af linux_jarvis.daemon
<pid> <repo>/.venv/bin/python3 -m linux_jarvis.daemon

$ uv run jarvis status
● Ligado há 0 s

  Modo       – ainda não construído
  Microfone  – ainda não construído
  Olhar      – ainda não construído
  Ouvindo    – ainda não construído
  Claude     – ainda não construído
  MCPs       – ainda não construído
  Lembretes  – ainda não construído
  Esperando  – ainda não construído
exit=0

$ uv run jarvis stop
Parei.
elapsed 0.08 s
exit=0

$ uv run jarvis mute; uv run jarvis mute off
Microfone fechado.
Microfone aberto.

# latency, 20 runs each, wall clock
uv run jarvis stop           median   89.1 ms  (min 80.0, max 101.2)
.venv/bin/jarvis stop        median   43.6 ms  (min 41.7, max 52.7)
.venv/bin/jarvis mute        median   44.5 ms  (min 41.2, max 48.1)
.venv/bin/jarvis status      median  277.6 ms  (min 261.6, max 328.3)
.venv/bin/python -c pass     median   20.9 ms  (min 19.3, max 25.5) <- interpreter floor

$ uv run jarvis status --json | head -8
{
  "pid": <pid>,
  "version": "0.1.0.dev0",
  "uptime": 10.838661670684814,
  "rows": {},
  "today": {},
  "subsystems": {
    "policy": {

$ uv run jarvis doctor
  ✓ Service and socket
  – policy: ainda não construído
  – memory: ainda não construído
  – schedule: ainda não construído
  ... (one line per module not built yet)

$ uv run jarvis "open the project"      # core (K03) not built yet
O que houve: Pedido por texto: ainda não faz parte desta versão.
Como consertar: Atualize quando sair uma versão nova: jarvis update
exit=1

$ uv run jarvis mode auto               # policy (K04) not built yet
O que houve: Os modos de permissão: ainda não faz parte desta versão.
Como consertar: Atualize quando sair uma versão nova: jarvis update
exit=1

$ uv run jarvis quit
O Jarvis desligou.

$ pgrep -af linux_jarvis.daemon || echo "no daemon"
no daemon

$ uv run jarvis stop    # after quit
O que houve: O Jarvis não está ligado.
Como consertar: Ligue com: jarvis
exit=3

$ tail -3 $JARVIS_HOME/state/log/daemon.jsonl
{"at": 1798487840.035, "level": "info", "logger": "linux_jarvis.daemon", "msg": "ready: 0 subsystems running"}
{"at": 1798487851.814, "level": "info", "logger": "linux_jarvis.daemon", "msg": "shutting down (jarvis quit)"}
{"at": 1798487851.816, "level": "info", "logger": "linux_jarvis.daemon", "msg": "stopped"}
$ .venv/bin/jarvis       # start again, without uv in front
● Ligado.
elapsed 0.46 s

$ stat -c "%A %U %n" $JARVIS_HOME/run/jarvis.sock
srw------- <user> $JARVIS_HOME/run/jarvis.sock

$ kill -TERM <daemon pid>   # clean shutdown on SIGTERM
daemon exited
socket removed
{"at": 1798487861.964, "level": "info", "logger": "linux_jarvis.daemon", "msg": "shutting down (signal SIGTERM)"}
{"at": 1798487861.965, "level": "info", "logger": "linux_jarvis.daemon", "msg": "stopped"}
```
