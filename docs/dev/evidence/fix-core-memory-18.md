# Core + memory fix pass: task 18 (repeat a new task faster, M3)

acceptance-2.md: 3 trips, then 3 again; no recipe saved or run. Memory's requests 1 and 2
for core (requests/integration.md, "From memory (fix pass)") were still open.

## What changed

- **Core posts each Jarvis tool call** (`core/bridge.py` `_call`): `memory.events.ToolCalled`
  with the turn id, tool, arguments and ok. The user's MCP servers are not posted. Memory
  saves the recipe from the turn's real actions (`recipes.from_turn`, already there).
- **Exact repeat runs before the first prompt** (`core/turn.py` `_repeat`, plan 168, 1635).
  When the request equals a `says` phrase of a recipe in use (`memory.recipes.exact`: case,
  accents, spaces and end punctuation aside; a `{param}` in the phrase takes any words and
  keeps their case), core calls `tools.call("recipe", {"action": "run", ...})` under the
  request and the turn's list token. Each step goes through policy, and a recipe whose steps
  need a yes asks once, with the whole list, at the start (plan 1109-1110). The first prompt
  gets one context line:
  - worked: `recipe: <name> already ran for this request (step 1 run: ok). Do not redo it; tell the user the result.`
  - refused: `recipe: <name> did not run: <why>. Tell the user and stop.`
  - failed: `recipe: <name> failed: <why>. Do the task step by step.` The recipe tool has
    already counted the failure (two in a row retire the recipe). If Claude then redoes the
    task by hand, that turn teaches the recipe again.
  The fuzzy `match` is not used here: learned recipes replay their old values. A recipe
  with a param that would stay empty never runs. Proactive requests never run one.
- **One acting call is enough to learn** (`memory/recipes.py` `LEARN_MIN_CALLS = 1`): a task
  Claude did in one call (2 trips) now repeats in 1 trip.
- **tests/tasks task 18 fake script** follows what real Claude did: no `recipe save` on the
  first run, and only an answer on the repeat. This hunk is in `tests/tasks/catalog.py`.
  That file also has the tests/tasks fixer's uncommitted edits, so this pass did not commit
  it. It is left in the working tree for that owner to commit. Requests item 3.

Deferred: request 4 (prompts/base.md "Learning" line). The base prompt is verbatim from
the plan, and memory now saves recipes without Claude.

## Proof

```
$ uv run pytest -q tests/unit/core tests/unit/memory tests/test_import_boundaries.py tests/contract
211 passed
$ uv run pytest -q -m "not desktop and not audio"
1366 passed, 25 deselected
$ uv run ruff check / ruff format --check / pyright   (core, memory, their tests)
All checks passed! / 47 files already formatted / 0 errors
```

New tests: `test_an_exact_repeat_runs_its_recipe_before_the_first_prompt` (1 trip, the
recipe ran once, other words and proactive requests do not run it),
`test_a_failed_recipe_falls_back_to_claude_and_counts_the_failure`,
`test_a_refused_recipe_step_stops_without_counting_a_failure`,
`test_each_jarvis_tool_call_is_posted_for_memory` (tests/unit/core);
`test_only_the_same_words_run_a_recipe_before_claude` and the one-call case in
`test_a_new_task_that_learns_a_recipe` (tests/unit/memory). Without the fix, the core tests
see no recipe run and no `ToolCalled`.

```
$ uv run python -m tests.tasks run 18 --fake      # script as committed before (Claude saves)
PASS  requests done/done; both runs wrote the 3 ERROR lines; trips to Claude 4 -> 2
$ uv run python -m tests.tasks run 18 --fake      # script without recipe save (catalog hunk)
PASS  requests done/done; both runs wrote the 3 ERROR lines; trips to Claude 3 -> 1
```

Real Claude, once, in the isolated headless lab (`tests/desktop/probe_headless_run.sh`,
`JARVIS_HOME=/tmp/jfix18/jh`, `JARVIS_SUBSYSTEMS=policy,memory,shell,integrations.vault,core`,
no audio, pty driver typing `s` at the two `[s/N]` questions). 2 real requests:

```
$ python -m tests.tasks run 18 --real --keep
? Posso? run cd ~/jarvis-provas/t18 && grep ERROR app.log > erros.txt && cat erros.txt && wc -l erros.txt   [s/N] s
? Rodar a rotina "junta-as-linhas-com-error-do"?
  1.: run command=cd ~/jarvis-provas/t18 && grep ERROR app.log > erros.txt && ..., changes=True              [s/N] s
     PASS  requests done/done; both runs wrote the 3 ERROR lines; trips to Claude 3 -> 1 (at most half)

turns:        (1, trips 3, done, "Pronto, juntei as três linhas com ERROR no erros.txt, ...")
              (2, trips 1, done, "Feito: as linhas com ERROR do app.log já estão no erros.txt.")
recipe_runs:  (junta-as-linhas-com-error-do, ok 1, trips 1)
recipe file:  says = [the request], one step: the run with changes = true (learned, not saved by Claude)
```

The fixture folder `~/jarvis-provas/t18` was deleted after the run.
