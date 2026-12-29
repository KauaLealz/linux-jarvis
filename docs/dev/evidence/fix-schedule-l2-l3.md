# Schedule fix pass: L2 and L3 end to end

Claude Code 2.1.353 with the real `claude-agent-acp` 0.120.1 (3 requests), and the fake Claude
of `tests/tasks/fake_agent.py` (no quota). Harness: `tests/unit/schedule/proof_l2_l3.py`.

## What changed

- **L2.** `schedule(action="add", when="after download", do="<notice>")` posts
  `WatchFor(kind="download", note=do, turn_id=...)` through policy (category edit), so Claude
  can arm the one-shot watch; no time job is created. The tool description says so (schedule
  contract 537 -> 619 characters, all 11 tools 4870 of 5000; snapshot regenerated).
  `jarvis watch --for download [--note TEXT]` sends the socket command watch already had;
  `jarvis watch` with neither an interval nor `--for` says what to give.
- **L3.** No code change. A routine is a repeating reminder whose `do` names the recipe; at the
  set time it runs as a Claude request (decision 2), the recipe's steps ask one question (a
  notification with buttons), and the result is the notification and the `last` field of
  `reminders`.

## Setup

One daemon per run, isolated as in docs/dev/libraries-desktop-audio.md section 15: an empty
private bus for the system bus, `dbus-run-session` for the session bus, temporary XDG dirs,
`GSETTINGS_BACKEND=memory`, no display. Subsystems: policy, memory, schedule, shell, core,
watch, plus `proofask`. Voice installs the question channel of scheduled requests but needs
the microphone, so `proofask` installs the same `audio.ask.NotificationAsk` in its place. The
fake notification server of the watch proofs records every notification and presses "Sim"
when the harness asks. Downloads is a temporary folder (`XDG_DOWNLOAD_DIR`). Requests go in
through the `jarvis` CLI.

```
$ uv run python -m tests.unit.schedule.proof_l2_l3            # fake Claude
$ JARVIS_REAL_ADAPTER=/tmp/jarvis-research-claude/bin/claude-agent-acp \
    uv run python -m tests.unit.schedule.proof_l2_l3 --real   # real Claude, 3 requests
```

With `--real` the recipe is saved without Claude (socket command `proof_recipe`) and the
routine is asked for "daqui a 1 minuto" instead of 9h, so its run comes during the proof.

## Real Claude run

```
$ jarvis watch off
  Parei de olhar. Para voltar: jarvis watch 1m

== L2 a request: 'Me avisa quando o download acabar.'
$ jarvis "Me avisa quando o download acabar."
  ✓ notify after the next download: O download terminou.
  Combinado, eu aviso quando o próximo download terminar.
  notification: {"id": 1, "at": 1798512621.01, "app": "Jarvis", "summary": "Download concluído", "body": "O download terminou.", "buttons": [""]}
  notified 0.15 s after the rename
  a second download, not asked for: 0 notifications (one-shot)

== L2 from the terminal
$ jarvis watch --for download --note "Chegou o instalador."
  Aviso quando o download terminar.
  notification: {"id": 2, "at": 1798512626.32, "app": "Jarvis", "summary": "Download concluído", "body": "Chegou o instalador.", "buttons": [""]}
  notified 0.10 s after the rename

== L3 save a recipe, then schedule it as a daily routine
$ (socket) proof_recipe
  saved recipe preparar-ambiente with 1 steps
$ jarvis "Daqui a 1 minuto, e depois todo dia nesse horário, prepara meu ambiente."
  ✓ remind at in 1m: Prepara o ambiente do usuário (rode a recipe preparar-ambiente).
  Agendado.
  Às 23:51 de hoje eu preparo seu ambiente, e depois repito todo dia nesse horário.
$ (socket) reminders
  {"id": "r1", "do": "Prepara o ambiente do usuário (rode a recipe preparar-ambiente).", "when": "2026-12-28T23:51:27", "repeat": "daily", "last": ""}
  waiting for the run
  notification: {"id": 3, "at": 1798512688.33, "app": "Jarvis", "summary": "Rodar a rotina “preparar-ambiente”?", "body": "1.: run command=mkdir -p ~/.cache/jarvis-l2l3-proof/fx/projeto &amp;&amp; echo pronto &gt; ~/.cache/jarvis-l2l3-proof/fx/projeto/LEIA.txt, changes=True", "buttons": ["Sim", "Não"]}
  pressing 'Sim' on the question
  notification: {"id": 4, "at": 1798512690.01, "app": "Jarvis", "summary": "Feito: Prepara o ambiente do usuário (rode a recipe preparar-ambiente).", "body": "Rodei a recipe preparar-ambiente e ela terminou sem erros, com a verificação ok.", "buttons": [""]}
  ~/.cache/jarvis-l2l3-proof/fx/projeto/LEIA.txt exists: True
$ (socket) reminders
  {"id": "r1", "do": "Prepara o ambiente do usuário (rode a recipe preparar-ambiente).", "when": "2026-12-29T23:51:27", "repeat": "daily", "last": "done: Rodei a recipe preparar-ambiente e ela terminou sem erros, com a verificação ok."}
$ jarvis log
  23:50   você      “Me avisa quando o download acabar.”
  23:50   fez       notify after the next download: O download terminou.
  23:50   fez       save recipe preparar-ambiente
  23:50   você      “Daqui a 1 minuto, e depois todo dia nesse horário, prepara meu ambiente.”
  23:50   fez       remind at in 1m: Prepara o ambiente do usuário (rode a recipe preparar-ambiente).
  23:51   lembrete  “Prepara o ambiente do usuário (rode a recipe preparar-ambiente).”
  23:51   fez       run mkdir -p ~/.cache/jarvis-l2l3-proof/fx/projeto && echo pronto > ~/.cache/jarvis-l2l3-proof/fx/projeto/LEIA.txt
  23:51   leu       run recipe preparar-ambiente
```

Claude picked `when="after download"` on its own from the tool description, and wrote the
recipe name into the routine's `do`. At the set time the routine ran as a `schedule` request:
one question for the recipe's step, "Sim", the step ran, the check passed, the notification
said what it did, and the routine moved to the next day with `last` filled.

## Fake Claude run (the 9h wording; `when` is 25 s ahead so the run comes during the proof)

```
$ jarvis watch off
  Parei de olhar. Para voltar: jarvis watch 1m

== L2 a request: 'Me avisa quando o download acabar.'
$ jarvis "Me avisa quando o download acabar."
  ✓ notify after the next download: O download terminou.
  Combinado, aviso quando o download terminar.
  notification: {"id": 1, "at": 1798512572.25, "app": "Jarvis", "summary": "Download concluído", "body": "O download terminou.", "buttons": [""]}
  notified 0.10 s after the rename
  a second download, not asked for: 0 notifications (one-shot)

== L2 from the terminal
$ jarvis watch --for download --note "Chegou o instalador."
  Aviso quando o download terminar.
  notification: {"id": 2, "at": 1798512577.51, "app": "Jarvis", "summary": "Download concluído", "body": "Chegou o instalador.", "buttons": [""]}
  notified 0.10 s after the rename

== L3 save a recipe, then schedule it as a daily routine
$ jarvis "Salva a receita preparar-ambiente: cria a pasta do projeto com um LEIA.txt."
  ✓ save recipe preparar-ambiente
  Salvei a receita preparar-ambiente.
$ jarvis "Todo dia às 9h, prepara meu ambiente."
  ✓ remind at 2026-12-28T23:50:02: Run the recipe preparar-ambiente to prepare the user's work environment, then say what it did.
  Agendei: todo dia às 9h preparo o seu ambiente.
$ (socket) reminders
  {"id": "r1", "do": "Run the recipe preparar-ambiente to prepare the user's work environment, then say what it did.", "when": "2026-12-28T23:50:02", "repeat": "daily", "last": ""}
  waiting for the run
  notification: {"id": 3, "at": 1798512602.14, "app": "Jarvis", "summary": "Rodar a rotina “preparar-ambiente”?", "body": "1.: run command=mkdir -p ~/.cache/jarvis-l2l3-proof/fx/projeto &amp;&amp; echo pronto &gt; ~/.cache/jarvis-l2l3-proof/fx/projeto/LEIA.txt, changes=True", "buttons": ["Sim", "Não"]}
  pressing 'Sim' on the question
  notification: {"id": 4, "at": 1798512602.39, "app": "Jarvis", "summary": "Feito: Run the recipe preparar-ambiente to prepare the user's work environment, then say what it did.", "body": "Preparei o ambiente: a pasta projeto e o LEIA.txt estão prontos.", "buttons": [""]}
  ~/.cache/jarvis-l2l3-proof/fx/projeto/LEIA.txt exists: True
$ (socket) reminders
  {"id": "r1", "do": "Run the recipe preparar-ambiente to prepare the user's work environment, then say what it did.", "when": "2026-12-29T23:50:02", "repeat": "daily", "last": "done: Preparei o ambiente: a pasta projeto e o LEIA.txt estão prontos."}
$ jarvis log
  23:49   você      “Me avisa quando o download acabar.”
  23:49   fez       notify after the next download: O download terminou.
  23:49   você      “Salva a receita preparar-ambiente: cria a pasta do projeto com um LEIA.txt.”
  23:49   fez       save recipe preparar-ambiente
  23:49   você      “Todo dia às 9h, prepara meu ambiente.”
  23:49   fez       remind at 2026-12-28T23:50:02: Run the recipe preparar-ambiente to prepare the user's work environment, then say what it did.
  23:50   lembrete  “Run the recipe preparar-ambiente to prepare the user's work environment, then say what it did.”
  23:50   fez       run mkdir -p ~/.cache/jarvis-l2l3-proof/fx/projeto && echo pronto > ~/.cache/jarvis-l2l3-proof/fx/projeto/LEIA.txt
  23:50   leu       run recipe preparar-ambiente
```

## Checks

| Item | Result |
|---|---|
| L2 | PROVEN: a request (real Claude) and `jarvis watch --for download` both notify 0.10-0.15 s after a `.part` is renamed; a second download is not notified (one-shot) |
| L3 | PROVEN: a daily routine set by a request (real Claude) runs the recipe at the set time as a `schedule` request, asks once, and shows what it did (notification, `reminders` `last`, `jarvis log`) |
| Tests | `test_after_download_arms_the_watch_once`, `test_watch_cli.py` (fail on the previous commit, pass now) |

## Not covered here

- When the watch subsystem is not running or the Downloads folder is missing, the tool path
  cannot tell: `WatchFor` goes on the bus and nobody acts. The socket command refuses with
  what + fix. Asked of watch in requests/integration.md.
- Scheduled requests can ask only while voice runs (it installs the `schedule` question
  channel). Without voice every question of a routine is a "no" and the step does not happen.
  Asked of voice/setup in requests/integration.md.
