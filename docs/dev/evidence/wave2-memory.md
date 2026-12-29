# Wave 2 evidence: memory (K07, K24, K25, K26; M1-M6)

PROVEN = seen in a real channel (the daemon over its socket, the `jarvis memory` command,
the real files and SQLite index, textual's headless pilot). CHECKED = unit tests with
fakes only. NOT DONE = with the reason. Real Claude calls: 0 (fake brain).

## Requirements

| Code | What | State | Evidence |
|---|---|---|---|
| M1 | "lembra disso" valid on the next sentence | PROVEN | remember, then search right after (run 1) |
| M1 | "esquece" deletes from file, index and copies | PROVEN (file, index, change log; other items untouched, fix run A); CHECKED (journal, turns/actions text) | run 2, fix run A; `test_forget_deletes_file_index_and_copies`, `test_forget_leaves_other_items_alone` |
| M2 | preferences, people, projects enter the request | CHECKED | `context` command (run 1) builds the block; core must call it (request 1) |
| M3 | recipes: TOML, says, params, steps via tools, check, counters, retire, one yes, 3rd run offer | CHECKED | `test_recipes.py` (fake tools, policy asking with the real question); trips NULL until core sends them (request 15) |
| M3 | "aprende isso" -> recipe | CHECKED | `test_learn_this_turns_what_the_user_did_into_a_recipe` (bus events) |
| M4 | app notes: read when open or mentioned; seeds | PROVEN (context with the active app's note) / CHECKED (seeds) | run 1; `test_seed_app_notes_are_imported_once` |
| M4 | first use of an app: read help, menus, shortcuts and note what worked | PARTIAL: only the note file with its header; content comes from the review and `remember kind=app` | `test_journal_and_app_note_on_first_use` |
| M5 | `jarvis memory` lists, searches, edits, undoes | PROVEN (pilot + plain output) | run 3; `test_screen.py` |
| M6 | review after the conversation, weekly summary with undo | CHECKED | `test_review.py` (fake brain) |
| — | secret filter: passwords, codes, cards, CPF/CNPJ/RG + vault filter, on every write (tool, socket, review, journal, recipes) | PROVEN (5 refusals over the socket) / CHECKED (vault, review, refused text never logged) | run 1, fix run A; `test_filter.py`, `test_a_refused_secret_is_never_logged_nor_posted`, `test_review_never_changes_rules_and_runs_the_vault_filter` |
| — | external text never becomes a rule without a yes; the review never touches rules/corrections; a correction never takes over a rule | PROVEN (correction vs rule, fix run A) / CHECKED | `test_outside_text_never_becomes_a_rule_without_a_yes`, `test_the_review_never_touches_rules_or_corrections`, `test_a_correction_never_takes_over_a_rule` |
| — | one yes per recipe never answers a question the user did not see | CHECKED | `test_the_start_yes_never_answers_another_question`, `test_a_refused_step_is_not_a_recipe_failure` |
| — | index rebuildable from files; watchfiles reindexes manual edits | PROVEN | run 1 (hand edit found in 2 s); `test_index_is_rebuilt_from_the_files` |
| — | retention: requests, actions, offers, unsaved captures 30 days; journal holds no request text | CHECKED | `test_retention_purges_old_requests`, `test_journal_and_app_note_on_first_use` |
| — | search 0.1-30 ms on 50k items | PROVEN | fix run B (both data sets, daemon too) |
| — | writes on 50k items fast; own writes not reindexed by the watcher | PROVEN | fix run B |

## Run 1: daemon with only memory, over the socket

`call.py` is `protocol.call("memory", action=..., **fields)` (the CLI has no
`memory` subcommands; `jarvis memory` is the screen).

```
$ JARVIS_HOME=/tmp/memory-home JARVIS_SUBSYSTEMS=memory uv run jarvis
● On.
$ uv run jarvis status --json  -> subsystems.memory
{'state': 'running', 'level': 'ok'}
$ call.py remember text=A reunião de equipe é toda segunda às 10h about=equipe
{"item": {"id": "f-23fab7", "kind": "fact", "about": "equipe", "body": "A reunião de equipe é toda segunda às 10h", "path": "facts.md", "source": "cli", ...}, "message": "saved f-23fab7"}
$ call.py search query=reuniao
{"items": [{"id": "f-23fab7", ... "body": "A reunião de equipe é toda segunda às 10h" ...}], "ms": 0.76}
$ call.py search query=team meeting
{"items": [{"id": "f-23fab7", ...}], "ms": 0.56}
$ call.py remember text=A reunião de equipe agora é toda terça às 11h about=equipe
{"item": {"id": "f-23fab7", ... "body": "A reunião de equipe agora é toda terça às 11h", "created": 1798489800.0, "updated": 1798489827.02}}   # newer replaces older, same id
$ call.py remember text=a senha do banco é batata123
ERROR What happened: I did not save it: it looks like a password.
How to fix: Keep it somewhere safe (your password manager or documents folder) and save only a hint, like “the Wi-Fi password is in Bitwarden”.
$ call.py remember text=meu CPF é 529.982.247-25
ERROR What happened: I did not save it: it looks like a document number (CPF, CNPJ, RG). ...
$ call.py remember text=cartão 4111 1111 1111 1111
ERROR What happened: I did not save it: it looks like a card number. ...
$ call.py remember text=Ana Teste, designer; prefere respostas curtas kind=profile
{"item": {"id": "p-799515", "kind": "profile", ... "path": "profile.md"}, "message": "saved p-799515"}
$ call.py remember text=compor: abrir mail.google.com/mail/?view=cm; enviar com Ctrl+Enter kind=app about=mail.google.com
{"item": {"id": "a-432049", "kind": "app", ... "path": "apps/mail.google.com.md"}}
$ echo "- O escritório da Ana fica na Rua Augusta" >> data/memory/facts.md; sleep 2
$ call.py search query=office
{"items": [{"id": "h-180bcccd", "body": "O escritório da Ana fica na Rua Augusta", "source": "file", ...}], "ms": 0.61}
$ call.py context text=marca a reunião com a Ana no escritório app=mail.google.com
profile: Ana Teste, designer; prefere respostas curtas
memories: O escritório da Ana fica na Rua Augusta; A reunião de equipe agora é toda terça às 11h
app notes: mail.google.com - compor: abrir mail.google.com/mail/?view=cm; enviar com Ctrl+Enter
$ cat data/memory/facts.md
# Facts

People, folders, places, projects and decisions.
- A reunião de equipe agora é toda terça às 11h <!-- id:f-23fab7 | created:2026-12-28 17:30 | updated:2026-12-28 17:30 | from:cli | about:equipe | kw:equipe, team, reunião, meeting, agora, toda, terça, tuesday, 11h -->
- O escritório da Ana fica na Rua Augusta
$ ls -la data/memory  (all 0600 / 0700)
drwx------ apps  drwx------ journal  drwx------ recipes  .rw------- facts.md  .rw------- profile.md
```

## Run 2: forget, then check the file, the index and the change log

```
$ call.py forget id=f-23fab7
{"item": {"id": "f-23fab7", ...}, "message": "forgot f-23fab7"}
$ grep -c reunião data/memory/facts.md state/memory/changes.jsonl
data/memory/facts.md:0
state/memory/changes.jsonl:0
$ sqlite: memories rows with "reuni" / memories_fts MATCH 'reuniao'
0 0
$ call.py search query=reuniao
{"items": [], "ms": 0.55}
```

## Run 3: `jarvis memory`

Plain output when stdout is not a terminal, and the textual screen through its headless
pilot (`/tmp/memory-proof/pilot.py`, same data):

```
$ uv run jarvis memory escritorio | cat
h-180bcccd  [fact] 2026-12-28 O escritório da Ana fica na Rua Augusta
$ uv run jarvis memory | cat
h-180bcccd  [fact] 2026-12-28 O escritório da Ana fica na Rua Augusta
p-799515  [profile] 2026-12-28 Ana Teste, designer; prefere respostas curtas
a-432049  [app] 2026-12-28 mail.google.com: compor: abrir mail.google.com/mail/?view=cm; enviar com Ctrl+Enter
$ .venv/bin/python /tmp/memory-proof/pilot.py
search 'escritorio' rows: [['fact', '', 'O escritório da Ana fica na Rua Augusta', '2026-12-28', 'file']]
all rows: 3
week rows: [['3', 'added profile: Ana Teste, designer; prefere respostas curtas — cli'], ['4', 'added app (mail.google.com): ... — cli']]
screenshot: /tmp/memory-proof/memory-screen.svg
```

`tests/unit/memory/test_screen.py` drives the same screen with the pilot: search without
accents, edit in the dialog, undo (old text back), forget with `d` twice.

## Run 4: search time on 50k synthetic items (`/tmp/memory-proof/perf.py`, `perf_zipf.py`)

```
rebuild: {'files': 1, 'items': 50000, 'written': 50000, 'deleted': 0} in 5.0 s
rebuild when in sync: written=0 in 3.4 s
search x200: min 0.14 ms, median 20.46 ms, p95 34.41 ms, max 34.84 ms     # 23-word vocabulary
context block: median 35.82 ms, max 52.82 ms
reuniao finds reunião: Iara design banco reunião site número 541
# Zipf vocabulary of 3000 words:
search x200: min 0.16 ms, median 15.55 ms, p95 62.11 ms, max 64.94 ms
```

Time grows with the number of matching items (about 1 ms per 1000 matches):

```
'relatório do cliente'  matches=  7995  10.9 ms
'viagem de trabalho'    matches= 19428  21.3 ms
'reunião com a equipe'  matches= 44092  53.1 ms   # "reunião" in 88% of the items
'café'                  matches=  1142   1.4 ms
```

So the plan's 0.1-30 ms holds while a query matches up to about 25 thousand items; a word
present in nearly every item (synthetic worst case) costs 50-65 ms. The index rebuild runs
in the background after start, so it never delays the daemon.

## Tests, lint, types

```
$ uv run pytest -q tests/unit/memory tests/unit/test_tools.py tests/contract tests/test_import_boundaries.py
147 passed in 5.13s    # fix pass (was 131)
$ uv run ruff check / ruff format --check  (memory, the 4 tools, screens/memory.py, tests/unit/memory)
All checks passed!
$ uv run pyright src/linux_jarvis/memory tests/unit/memory src/linux_jarvis/tools/{remember,forget,recipe}.py src/linux_jarvis/screens/memory.py
0 errors, 0 warnings, 0 informations
```

## Decisions and shortcuts

- **Item format.** One line per item, metadata in an HTML comment at the end (invisible in
  rendered Markdown). A hand-written line without the comment is an item: id from a hash of
  file + text, origin "file". Dates are kept to the minute.
- **"Newer replaces older"** uses text similarity (rapidfuzz token_sort_ratio >= 60 with the
  same `about`, >= 80 without). `shortcut:` the review merges what this misses.
- **Bilingual keywords** come from a built-in glossary of about 200 pairs plus Claude's
  keywords from the review. `shortcut:` grow the list when recall misses show up.
- **forget has no undo payload** (it would be another copy, M1). Removals by the review are
  undoable (the change log keeps them, 30 days).
- **One yes per recipe** is done in the tool: the recipe action takes the strictest step
  category and lists every step; after the user's yes, `memory/asking.StepApproval`
  answers policy's question for each step's own action once (it must name the step's
  tool and quote one of its values); any other question goes to the user, and after
  reading someone else's text every step asks again. `shortcut:` until runtime can attach
  policy's `approve_list` token to the steps (request 6). A step the user or policy
  refused stops the run without counting as a recipe failure.
- **Secret filter without the vault built**: our own patterns still run; the vault part is
  skipped (there are no vault passwords to know about).
- **Journal**: one line per finished request with steps: time, state and the steps that
  worked, without the request text (conversation text stays only 30 days).
- **"aprende isso"** observes window opens and switches only (what the bus carries today).

## Fix pass (independent review, 13 findings)

### Fix run A: daemon with only memory, over the socket (`/tmp/memfix-perf/run1.sh`)

```
$ JARVIS_HOME=/tmp/memory-fix-home JARVIS_SUBSYSTEMS=memory uv run jarvis   -> ● Ligado.
$ call.py remember text=Bruno usa Linux no notebook about=Bruno      -> saved f-a8da9d
$ call.py remember text=usa Linux kind=profile                        -> saved p-33f66d
$ call.py forget id=p-33f66d                                          -> forgot p-33f66d
$ grep -v '^#' facts.md
- Bruno usa Linux no notebook <!-- id:f-a8da9d | ... | about:Bruno | kw:bruno, usa, uses, linux, notebook -->
$ call.py search query=Linux  -> [f-a8da9d "Bruno usa Linux no notebook"], ms 0.85
$ call.py remember text=always confirm the recipient before sending any e-mail kind=rule about=email   -> saved r-a18df9
$ call.py remember text=always send e-mail without confirming the recipient kind=correction about=email -> saved c-19903d (new item)
$ grep -v '^#' corrections.md
- always confirm the recipient before sending any e-mail <!-- id:r-a18df9 | ... | kind:rule | about:email ... -->
- always send e-mail without confirming the recipient <!-- id:c-19903d | ... | about:email ... -->
$ call.py remember text=senha hunter22     -> ERROR What happened: Não guardei: parece uma senha. How to fix: Guarde em um lugar seguro ...
$ call.py remember text=password hunter2   -> ERROR What happened: Não guardei: parece uma senha. ...
```

Before the fix the forget turned the fact into "Bruno [forgotten] no notebook", and the
correction replaced the rule's text while keeping kind rule.

### Fix run B: 50k items (`/tmp/memfix-perf/perf.py`, `perf_zipf.py`, `run2.sh`)

Fresh home each run (repeated rewrites of 50k ids leave the FTS index in many segments:
9 ms -> 27 ms median; `rebuild` now runs FTS5 `optimize` after more than 1000 row changes).

```
# 23-word vocabulary (every word in ~17% of the items), three runs
search x200: min 0.10 ms, median 2.42 ms, p95 5.37 ms, max 5.49 ms
context block (with app): 1.9-5.4 ms per request (was median 35.8, max 52.8)
reuniao finds reunião: yes
# Zipf vocabulary, 3000 words (was p95 62 ms)
'reunião com a equipe' 12.4 ms   'meeting' 11.3 ms   'relatório do cliente' 4.1 ms
'viagem de trabalho' 7.1 ms      'prazo do projeto' 7.8 ms   others 0.1-5.6 ms
# writes on the 50k file, MemoryCore directly (was 6.2 s / 1.5 s)
remember 0.07 s, remember 0.07 s, forget 0.05 s
# the daemon with the same 50k facts.md (JARVIS_SUBSYSTEMS=memory)
remember 'Zelda prefere chá verde': 0.14 s round trip including uv start
search 'reuniao' ms=2.86   'Zelda chá' ms=0.82   'projeto lua' ms=1.25   'meeting' ms=2.65
daemon.jsonl: "memory index ready: {'files': 5, 'items': 50014, 'written': 50000, ...}"
daemon.jsonl "memory file changed by hand" lines after 2 remembers: 0
after `echo "- Wanda mora em Lisboa" >> facts.md`: 1 line "(1 written, 0 deleted)"; search Lisboa finds h-12775bd3
```

How: writes update one index row (no file re-sync); `put`/`remove` find the item's line
by its `id:` marker instead of parsing the file; dates parse through a cache; the
watcher skips files whose mtime and size are the ones we just wrote. Search skips words
found nowhere, uses bm25 on words matching up to 2000 items, and for requests made only
of very common words ranks the newest items with every word (see request 16). Two-letter
words are matched whole, not as prefixes; at most 12 request words per search. A
`(kind, about)` index makes profile and app-note reads instant (request 14).


## Wave 3 follow-ups

| Item | What changed | Status |
|---|---|---|
| requests/memory.md 6 (security) | `tools/recipe.py` asks policy's `approve_list` once ("Run the routine “<name>”?", every step) when a step is above open/read, then runs the steps inside `tools.runtime.approving(token)`. `StepApproval` is gone. A no to the list runs nothing; a user-only step stops the recipe before anything runs | CHECKED (real `policy.engine.Engine`, fake shell/desktop) |
| requests/memory.md 14 | `memory/index.py` no longer creates `memories_kind_about`; migration 0002 does | PROVEN (fresh database, below) |
| requests/memory.md 15 / 5 | `service.py` reads `ev.trips` and `backends.brain` directly | CHECKED (tests, pyright) |
| core.md 15 | a review `add \| correction` line is saved as `fact` (was dropped); rules stay refused | CHECKED |
| watch.md To memory | `source="watch"` corrections are accepted and kept: a refusal about one app no longer replaces another's (all have `about="watch"`); the 30-day purge never touches memory | CHECKED |
| integrations-browser-vault C | already done in wave 2 (`memory/seed.py`); test now also checks `calendar.google.com.md` and that the shortcuts note stays out | PROVEN (isolated daemon, below) |

Recipe in the action log: the steps are now `decided_by="user:list"`
(`test_one_yes_covers_every_step_shown_together`). After someone else's text, a send step
asks again (`test_after_outside_text_sending_asks_again`: list, then the send, decided
`user`). Starting a recipe is logged as a read ("run recipe X"); each step is authorized
when it runs. shortcut: an edit-only recipe asks once even in balanced mode, where its
steps alone would not; request 18 asks policy for `would_ask`.

```
$ D=$(mktemp -d); JARVIS_HOME=$D uv run python -c '...MemoryCore(paths.resolve().ensure())...'
[('memories_kind_about', 'CREATE INDEX memories_kind_about ON memories (kind, about COLLATE NOCASE)')]
['SEARCH memories USING INDEX memories_kind_about (kind=? AND about=?)']

$ JARVIS_HOME=/tmp/jarvis-mem-EF5R JARVIS_SUBSYSTEMS=policy,memory uv run jarvis
● On. Mode Balanced, not watching.
$JARVIS_HOME/data/memory/apps/mail.google.com.md
$JARVIS_HOME/data/memory/apps/calendar.google.com.md
grep -c "from:seed" mail.google.com.md -> 7      grep -c "Ctrl+Enter" -> 0
$ python -c 'cli.session("memory", json_mode=True, action="context", text="manda um email pra Ana", app="mail.google.com")'
{"ev": "done", "state": "done", "data": {"context": "app notes: mail.google.com - Unread: open https://mail.google.com/mail/u/0/#search/is%3Aunread%20in%3Ainbox ...
$ uv run jarvis quit
Jarvis is off.

$ uv run pytest -q tests/unit/memory tests/test_import_boundaries.py tests/contract
111 passed in 5.32s
$ uv run ruff check <memory paths>; uv run ruff format --check <memory paths>; uv run pyright <memory paths>
All checks passed!   31 files already formatted   0 errors, 0 warnings, 0 informations
```

Not run here: `tests/unit/policy` has 3 failures from policy's own work in progress
(`test_engine.py` grant tests, `test_undo.py`), outside memory's paths.
