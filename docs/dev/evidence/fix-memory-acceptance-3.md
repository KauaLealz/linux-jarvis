# Memory fix pass: follow-ups are no recipes, learning skips only the same task (acceptance-3)

acceptance-3.md, requests/integration.md "From acceptance-3" items 1 and 2: task 17's
"continua" was learned as `continua.toml` with the write loop (a later bare "continua" would
run it before Claude after one yes), and task 18 learned nothing because task 12's recipe
name scored 86 against its request through shared path words.

## What changed

- **A request must name a task** (`memory/recipes.py` `task_like`): at least 2 distinctive
  words (`task_words`: no path token, no stopword, no word of `CONTROL_WORDS`, a pt+en list
  of follow-ups, answers and fillers: continua, de novo, again, sim, pode, ok, pare, ...),
  and it must not start by resuming (`CONTINUE_WORDS`: continua, retoma, termina, again,
  repete, ...; fillers like "ok," or "Jarvis," before it are skipped). Only such a request:
  - is learned as a recipe (`from_turn`; so `LEARN_MIN_CALLS = 1` holds only for task-like requests);
  - runs a recipe before the prompt (`exact`, called by `core/turn.py` `_repeat`);
  - finds one for the `recipes:` context line (`match`);
  - is kept as a `says` phrase (`validate` on load and save, `RecipeFiles.save`). An old
    `continua.toml` loads with `says = []`, and its one-word name is not task-like, so it never
    matches or runs. The file stays; `recipe run name=continua` by name still works.
- **Fuzzy match on distinctive words** (`RecipeFiles.match`): both sides are scored on
  `task_words`, so shared folder names give no match. The name stands in only for a recipe
  without phrases. The shorter side must have at least 0.6 of the longer side's words, both
  ways, so a 2-word phrase no longer matches every long request that contains it.
- **Learning skips only the same task** (`memory/service.py` `_learn_turn`): when `exact`
  finds a recipe for the same words, or a recipe has the same steps. A fuzzy look-alike no
  longer blocks it. Names come from the first 6 distinctive words (no path parts). A taken
  name gets `-2`, `-3`, so two tasks never merge into one file.

Limit: a one-word request ("ambiente", "faz backup" with 1 distinctive word after the
control list) is no longer learned or run before Claude; Claude still sees the recipe list.

## Proof

```
$ uv run pytest tests/unit/memory tests/unit/core tests/test_import_boundaries.py tests/contract -q
227 passed
$ uv run ruff check && uv run ruff format --check && uv run pyright
All checks passed! / 350 files already formatted / 0 errors, 0 warnings, 0 informations
```
The 13 new test cases (`test_recipes.py` task_like table, follow-up, shared folders;
`test_service.py::test_learning_skips_only_the_same_task`;
`test_turn_fake_acp.py::test_a_follow_up_never_runs_a_recipe_before_the_prompt`) all fail
on the code before this pass. Two core tests used phrases that name no task ("abre a coisa",
"lembra aquilo") and now say what they open or remember.

Acceptance-3's real recipe files (`/tmp/jarvis-accept3-home/data/memory/recipes`):
`continua` loads with no phrases; `exact("continua")` and `match("continua")` are None;
task 18's request matches nothing (it matched task 12's recipe before).

```
$ uv run python -m tests.tasks run 17 18 --fake      # one daemon, the failing sequence
PASS 17 ... 'continua' finished; 30 of 30 files
PASS 18 ... the repeat ran the recipe learned from the first run; trips 3 -> 1
recipes left: junta-linhas-error-arquivo.toml   (no continua.toml)
```

Real Claude, isolated lab (`tests/desktop/probe_headless_run.sh` + `tests/tasks/lab/env.sh`,
`JARVIS_HOME=/tmp/jfm/home`, subsystems policy, memory, shell, core; no voice). The home was
seeded with acceptance-3's real task 12 recipe and `continua.toml`, then `run 18 --real`
(answers typed through a pty):

```
? Posso? run cd /home/user/jarvis-provas/t18 && grep ERROR app.log >> erros.txt; ...  [s/N] s
? Rodar a rotina “junta-linhas-error-arquivo”?                                             [s/N] s
PASS  requests done/done; both runs wrote the 3 ERROR lines; the repeat ran the recipe
      learned from the first run; trips to Claude 2 -> 1 (at most half)
```
Real requests: 4 (a first attempt had no terminal to answer the yes, so the write was refused
and nothing was learned, which is correct; the second attempt above passed).
