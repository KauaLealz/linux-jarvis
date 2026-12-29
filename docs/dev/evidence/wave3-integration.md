# Wave 3 evidence: foundation integration of the module requests

Date: 2026-12-28. Real Claude calls: 0. No desktop, microphone or speaker was touched.

## Status per item

| Item | Status | Evidence |
|---|---|---|
| Whole suite green | CHECKED | `uv run pytest -q -m "not desktop and not audio"`: 1038 passed, 1 xfailed (capture O6, waits on core + policy) |
| ruff check, ruff format --check, pyright | CHECKED | all clean, pyright 0 errors |
| I7-1 `jarvis --json status` | PROVEN | real daemon (`JARVIS_SUBSYSTEMS=none`), below; `test_json_flag_before_a_command` |
| I7-2 JSON error before the first event | PROVEN | real CLI with the daemon off, below; `test_not_running_in_json_mode_prints_a_json_error` |
| I7-3 question and answer in JSON | CHECKED | `test_json_mode_shows_the_question_and_the_answer` (real socket server and CLI, no terminal) |
| I7-4 empty pipe in JSON mode | PROVEN | real CLI, below; `test_an_empty_pipe_in_json_mode_is_a_json_error` |
| Show-only `say` prints no empty line (core 2) | CHECKED | `test_a_show_block_prints_no_empty_line` |
| Handler raising CancelledError gets `done(cancelled)` (core 3) | CHECKED | `test_handler_raising_cancelled_still_ends_with_done` |
| `runtime.approving` stamps the list token (memory 6) | CHECKED | `test_approving_stamps_the_list_token_on_every_step` |
| `host_of` gives the vault's host (A3) | CHECKED | `test_host_of_matches_the_vault` |
| Origin coercion, stub is not a running policy | CHECKED | `test_origin_given_as_text_becomes_the_enum`, `test_the_stub_is_not_a_running_policy` |
| Migrations 0002/0003, newer database refused | CHECKED | `test_migrations_add_the_kind_index_and_turn_timings`, `test_a_database_from_a_newer_version_is_refused` |
| `DaemonReady` after every subsystem, ask channel per origin | CHECKED | `test_daemon_ready_comes_after_every_subsystem`, `test_ask_channel_per_origin` |
| Tool schema within budget | CHECKED | 4788 of 5000 characters (`tests/contract/test_tool_schema.py`) |
| `jarvis mcp import/on` answering questions | CHECKED (code) / NOT DONE (run) | streams through `cli.session`; not run against real MCP servers (off-limits) |

## Real CLI runs

```
$ export JARVIS_HOME=$(mktemp -d /tmp/jarvis-int-XXXX) JARVIS_SUBSYSTEMS=none
$ uv run jarvis </dev/null
● Ligado.
$ uv run jarvis --json status </dev/null | head -c 120
{
  "pid": 1726783,
  "version": "0.1.0.dev0",
  ...
exit=0
$ printf '' | LANG=pt_BR.UTF-8 uv run jarvis --json
{"ev": "done", "state": "failed", "error": {"code": "bad_argument", "what": "Nada chegou pelo pipe.", "fix": "Mande o próprio pedido pelo pipe, por exemplo: echo \"abre o projeto\" | jarvis --json"}}
exit=1
$ uv run jarvis quit </dev/null
O Jarvis desligou.
$ uv run jarvis --json hi </dev/null
{"ev": "done", "state": "failed", "error": {"code": "daemon_not_running", "what": "O Jarvis não está ligado.", "fix": "Ligue com: jarvis"}}
exit=3
```
