# Memory fix pass (after the acceptance run)

## Task 18: no recipe after a new task (M3)

Why it failed (acceptance.md: 2 trips, then 3; no recipe saved or used):

1. Saving depended on Claude. The base prompt says to save "when a task with several steps
   worked"; real Claude did the task in one call and saved nothing. Nothing else saved it.
2. Even with a recipe, a repeat through the `recipe` tool costs 2 trips (the call, then the
   answer), so a task done in 2 trips can never use "at most half". Only a recipe run
   before the first prompt (plan 168, 1635: "1 a 2" trips) reaches 1.

Fixed in memory: a turn that worked teaches its recipe by itself (`recipes.from_turn`,
`MemorySubsystem._learn_turn`). Needs core to post `memory.events.ToolCalled` from
`core/bridge.py` (requests/integration.md, "From memory (fix pass)" 1); point 2 is
request 2 there.

```
$ uv run pytest -q tests/unit/memory tests/test_import_boundaries.py tests/contract
123 passed

# throwaway copy of the tree with the bridge post added and the fake script's
# explicit `recipe save` removed (real Claude did not save):
$ python -m tests.tasks run 18 --fake
daemon.jsonl: recipe junta-as-linhas-com-error-do learned from turn 1 (1 steps)
repeat prompt: "recipes: junta-as-linhas-com-error-do (worked 0 times)"
recipe run: "step 1 run: ok"   -> both runs wrote the 3 ERROR lines
FAIL  trips to Claude 3 -> 2 (at most half)      <- point 2, core

# the tree as committed (the scripted save still runs):
$ python -m tests.tasks run 18 --fake
PASS  requests done/done; both runs wrote the 3 ERROR lines; trips to Claude 4 -> 2
```

Not run with `--real`: without the bridge post nothing learns the recipe, and without
point 2 the repeat costs at least 2 trips, so the run would fail on trips for a known
reason and spend quota for nothing.

## Tool outputs pruned and cleared on forget (plan 952, M1)

`retention.expire_files` also deletes `state/outputs/` files older than
`privacy.keep_conversations_days`, and pictures after one day; `retention.drop_copies` deletes
the outputs that quote a forgotten item. Tests:
`test_backups_and_saved_conversations_expire_with_the_requests`,
`test_forget_deletes_the_backups_and_saved_conversations_that_hold_it`.

## Disk full on memory writes

`MemoryService.run` turns `SQLITE_FULL` and `ENOSPC`/`EDQUOT` into `memory_disk_full` ("The disk
is full, so Jarvis cannot save to its memory." / "Free some space on the disk, then ask
again."). Test `test_a_full_disk_says_so_with_a_fix`: a database capped at its size
(`PRAGMA max_page_count`) and a recipe write raising `ENOSPC`, both through the tools.
