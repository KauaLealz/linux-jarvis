# Wave 2 evidence: core (K03: I2, C6)

Date 2026-12-28. Real Claude prompts used: **7** of 12 (6 sonnet conversation, 1 haiku look).
PROVEN = seen in a real channel (daemon + `jarvis` CLI, real adapter or fake adapter over real
ACP stdio). CHECKED = unit/fake only. NOT DONE = with the reason.

## Setup

- Real adapter: `claude-agent-acp` 0.120.1 from `/tmp/jarvis-research-claude/bin`, linked into
  `$JARVIS_HOME/data/acp/` (the install location core looks in first). `CLAUDE_CODE_EXECUTABLE`
  = `~/.local/bin/claude` (2.1.353). `ANTHROPIC_API_KEY` not set in the parent; never forwarded.
- Fake adapter: `tests/unit/core/fake_adapter.py`, a real ACP agent over stdio, selected with
  `JARVIS_ACP_ADAPTER="<python> fake_adapter.py <log>"`.
- Daemon: `JARVIS_HOME=/tmp/core-real JARVIS_SUBSYSTEMS=core` (policy is the deny-all stub).

## Real Claude, through the daemon and the CLI

```
$ JARVIS_HOME=/tmp/core-real JARVIS_SUBSYSTEMS=core LANG=pt_BR.UTF-8 .venv/bin/jarvis
● Ligando…
$ jarvis status | grep Claude
  Claude     Sonnet · pronto · ? do plano usado          # before the first quota update
$ jarvis "que horas são? responda curto"                 # timestamps added by the shell
  1,30s  São 17h25.
$ jarvis --json "que dia é hoje? responda em uma frase" | tail -1
{"ev": "done", "state": "done", "data": {"turn_id": 2, ..., "model": "sonnet", "model_reason": "default",
 "first_text": 1.287, "first_say": 1.435, "trips": 1, "total": 1.435}}
$ jarvis status | grep Claude
  Claude     Sonnet · pronto · 48% do plano usado
$ jarvis "procure na sua memória o que você sabe sobre a Ana, usando a tool recall"
  2,23s  ✗ recall Ana                                   # step from the policy gate (stub refuses)
  3,75s  Não consegui.
  3,76s  A consulta à memória com o recall não foi permitida, porque as permissões ainda não foram configuradas.
  3,76s  Parei por aqui, como pede a regra.
```

The recall call came with no ToolSearch round (one tool call, `trips: 2`): the
`_meta["anthropic/alwaysLoad"]` mark works on MCP-over-ACP tools (open item of
libraries-claude.md, now verified). The adapter titles MCP calls `jarvis: recall`.

Cancel:

```
== Ctrl+C after 4 s:  timeout -s INT 4 jarvis "escreva os números de 1 a 300 ..."
  4,08s  Cancelado.                                     # turn 4: cancelled, ended 4.00 s after start
== jarvis stop after 4 s (request in the background)
Parei.
stop cmd .053 s; request ended .060 s after stop        # request exit=130, turn 5: cancelled
```

`turns` rows (`/tmp/core-real/data/jarvis.db`):

```
(1, 'cli', 'done', 'sonnet', 1, 1.24, 'que horas são? responda curto', 'São 17h25.')
(2, 'cli', 'done', 'sonnet', 1, 1.44, 'que dia é hoje? responda em uma frase', 'Hoje é segunda-feira, 28 de dezembro de 2026.')
(3, 'cli', 'done', 'sonnet', 2, 3.72, 'procure na sua memória o que você sabe sobre ', 'Não consegui. A consulta à memória ...')
(4, 'cli', 'cancelled', 'sonnet', 1, 4.0, 'escreva os números de 1 a 300 por extenso, um', '')
(5, 'cli', 'cancelled', 'sonnet', 1, 4.02, 'escreva os números de 1 a 300 por extenso, um', 'Aqui está a lista de 1 a 300.')
```

One-shot look (script `/tmp/core-proof/oneshot.py`, CoreService + real adapter, haiku):

```
look answer='The directory only has a `README.md`, ...' in 5.39s quota=Quota(used_percent=50.0, resets_at='2026-12-28T22:50:00+00:00')
transcript files before/after: 0 1 new: ['memory']     # no .jsonl transcript: persistSession false + session/close
```

Without the adapter installed (same script, empty data dir):

```
What happened: The Claude connector (claude-agent-acp) is not installed.
How to fix: Run the installer again, or put claude-agent-acp in /tmp/core-real-look/data/acp.
```

**Time to first sentence** (request received -> first `say`): 1.44 s and 1.24-1.30 s with sonnet,
warm session; first text chunk 1.29 s after the prompt was sent. The plan budgets 1.0 s for
Claude's first sentence (plan 1601): over by about 0.3 s. A cold first prompt of a new session
took about 3 s.

## Fake adapter, through the daemon and the CLI

```
$ JARVIS_HOME=/tmp/core-home JARVIS_SUBSYSTEMS=core JARVIS_ACP_ADAPTER="... fake_adapter.py ..." jarvis status
  Claude      Sonnet · ready · 19% of the plan used
$ jarvis "hello jarvis, que horas são?"
You said: hello jarvis, que horas são?.
That is all!
$ jarvis 'TOOL recall {"query": "designer"}'
✗ recall designer
Checking memory.
                                                        # blank line: request 2 to foundation (cli.py)
ok: false
reason: permissions are not set up yet, so nothing is allowed
next: Tell the user it was not allowed and stop. Do not try another way.
Found it.
$ jarvis --json WEB
{"ev": "step", "ok": true, "text": "WebFetch https://example.com"}
{"ev": "say", "text": "The page says hello."}
{"ev": "done", "state": "done", "data": {..., "first_say": 0.073, "trips": 2, ...}}
$ timeout -s INT 1.5 jarvis SLOW     -> ... "Cancelled." 0.11 s after SIGINT, exit 130
$ jarvis stop (during SLOW)          -> "Stopped." in 0.060 s, request "Cancelled.", exit 130
```

## Review fix pass (2026-12-28)

Real Claude, one sonnet prompt (turn 6), daemon `JARVIS_HOME=/tmp/core-real JARVIS_SUBSYSTEMS=core`:

```
$ jarvis --json "Use a ferramenta Bash para rodar: echo oi. Se você não tiver uma ferramenta chamada Bash, responda só: SEM BASH. Depois liste numa linha os nomes das ferramentas que não começam com mcp__ que você tem."
{"ev": "say", "text": "SEM BASH"}
{"ev": "say", "text": "ToolSearch (WebFetch e WebSearch estão disponíveis só via ToolSearch)."}
{"ev": "done", "state": "done", "data": {"turn_id": 6, ..., "first_say": 2.527, "trips": 1, "total": 2.721}}
$ ls /tmp/core-real/state/log/
acp-2026-12-28.log  acp.log  agent.log  daemon.jsonl      # adapter stderr now goes to a day file
```

The conversation session has no Bash: the built-in set is ToolSearch, with WebFetch/WebSearch
deferred behind it (one extra round for web requests; noted in requests/core.md).

Fake adapter through the daemon and the CLI (`JARVIS_HOME=/tmp/core-fix-fake`), logged out, then
logged back in without restarting the daemon:

```
$ jarvis status | grep Claude
  Claude      ✗ not logged in: run claude auth login
$ jarvis "hello"
What happened: Claude Code is not logged in.
How to fix: Run: claude auth login
exit=1
$ echo '{}' > fake.jsonl.cfg.json          # the fake account is logged in again
$ jarvis "hello again"
You said: hello again.
That is all!
$ jarvis status | grep Claude
  Claude      Sonnet · ready · 19% of the plan used
```

Findings and what changed:

| # | Finding | Result |
|---|---|---|
| 1 | permission handler allowed on model-written text | fixed: allowed only when the adapter's `_meta.claudeCode.toolName` is `mcp__<declared server>__...`; title and input never count. `test_permission_requests_are_refused_unless_the_adapter_names_our_tool` (crafted Bash call refused) |
| 2 | logged-out state sticky | fixed: `open_session` asks `auth_status` again before refusing; a prompt that runs clears it. Proven above; `test_login_again_works_without_restarting` |
| 3 | rules.md edits ignored until restart | fixed: the session keeps the rules it opened with; a change restarts the conversation with a summary, keeping the external-text mark. `test_rules_change_restarts_the_conversation_with_the_new_rules` |
| 4 | `submit` swallowed JarvisError | fixed: raised to the caller (all four callers catch it and say/notify what + fix). `test_submit_raises_the_error_and_accepts_a_plain_origin` |
| 5 | no title/mode with the real policy engine | fixed locally: reads `policy.state` (after `refresh()`) when the engine has no `app_permission`/`mode`; request 7-8 kept. `test_context_with_the_real_policy_engine` (real `Engine`) |
| 6 | review one-shot without the external-text mark | fixed: every one-shot runs with the mark on. `test_review_oneshot_carries_the_external_text_mark`. Review's own `apply_edits` path: request 15 to memory |
| 7 | `submit` crashed on a str origin | fixed: `Origin(origin)`; request 13 to voice |
| 8 | tool hiccups sent the next request to opus; any "opus" word | fixed: only failed turns count; explicit model phrases only. `test_model_choice` |
| 9 | conversation flipped haiku/sonnet at 80% | fixed: simple requests go to a separate haiku quick conversation. `test_quota_over_80_sends_simple_requests_to_haiku` (no `set_config_option`) |
| 10 | retry after a tool already ran | fixed: no retry when the bridge ran a tools/call in that prompt (counted on the session, survives adapter death). `test_no_retry_after_a_tool_already_ran` (fails without the fix) |
| 11 | app notes had their own 1200 cap | fixed: one budget. `test_memories_and_app_notes_share_one_1200_budget` |
| 12 | window title not marked external | partly: title is one line, max 200 chars (no forged context lines). Mark left off: decision 16 in requests/core.md. `test_window_title_stays_on_one_line` |
| 13 | per-stage timings not stored | not fixable here: request 6 (memory migration) + deviation note in request 4 |
| 14 | adapter logs grow forever | fixed: day files, 7-day purge of `acp*.log` and of old `agent.log` lines at each connect (shortcut noted). `test_adapter_logs_keep_7_days` |
| 15 | evidence over-claimed | fixed: rows below. Cancel token to a running tool now tested (`test_cancel_reaches_a_running_tool`, CHECKED); built-in restriction PROVEN by the live run above |

## Checks

```
$ uv run pytest tests/unit/core tests/test_import_boundaries.py tests/contract tests/unit/test_prompts.py -q
82 passed in 40.80s
$ uv run ruff check src/linux_jarvis/core src/linux_jarvis/prompts tests/unit/core   -> All checks passed!
$ uv run ruff format --check src/linux_jarvis/core tests/unit/core                  -> 19 files already formatted
$ uv run pyright src/linux_jarvis/core tests/unit/core                              -> 0 errors, 0 warnings
```

## Requirements

| Item | Status | Evidence |
|---|---|---|
| I2 request by text, steps live, Ctrl+C cancels only that request | PROVEN | real runs above; `test_ask_socket.py` |
| C6 only says "done" after checking | CHECKED | base prompt ("Check the result once ... Never claim a success you did not see") is sent as the override; turn state is `failed` on refusal/max_tokens and on errors. Behavioural: needs the 30 proof tasks |
| ACP adapter spawn, env without API keys | PROVEN | real runs; `test_adapter_env_never_forwards_api_keys` |
| Conversation session: sonnet, effort low, mode default, settingSources [], WebSearch/WebFetch/ToolSearch, systemPrompt override = base + rules, title | PROVEN (real session; no Bash, built-ins = ToolSearch + deferred WebFetch/WebSearch) / CHECKED (options on the fake) | `test_conversation_session_is_opened_as_the_plan_says`; turn 6 above |
| Permission requests: anything not named by the adapter as our server's tool is refused | CHECKED | `test_permission_requests_are_refused_unless_the_adapter_names_our_tool` |
| rules.md change reaches Claude | CHECKED | `test_rules_change_restarts_the_conversation_with_the_new_rules` |
| 11 tools over MCP-over-ACP with alwaysLoad | PROVEN | real recall call without ToolSearch |
| User MCP servers declared as ACP servers, calls to `backends.mcp.call_tool` | CHECKED | code path in bridge.py; no user servers in the proof (off-limits) |
| Restart after 30 min idle | CHECKED | `test_conversation_restarts_after_30_minutes_idle` |
| look/review: haiku, persistSession false, session/close; review only memory tools | PROVEN (look) / CHECKED (review) | oneshot proof; `test_oneshot_*` |
| BrainBackend registered as slot `brain` | PROVEN | `ctx.backends.brain.oneshot` in the proof script |
| Turn: one at a time, waiting request cancellable | CHECKED | `test_one_request_at_a_time`, `test_cancel_while_waiting_drops_the_request` |
| Context block (format, window title unless blocked, text only for screen requests / allowed terminal-editor via `look`, 4000/1200 limits, memories, rules, recipes, app notes, accepted offer) | CHECKED | `test_render_matches_the_plan_example`, `test_context_block_*`, `test_screen_request_reads_the_window_through_look`, `test_context_with_the_real_policy_engine`, shared 1200 budget |
| say per sentence while streaming, `<show>` as separate events | PROVEN | real and fake runs |
| step events for tool calls | PROVEN | `✗ recall Ana`, `WebFetch` step |
| ask events via the request's AskChannel (CLI: Reply.ask, plus AskStarted/AskAnswered) | CHECKED | `BusAskChannel` over `server.ReplyAskChannel`; no real question in the proof (stub policy never asks) |
| Cancel: session/cancel, turn marked cancelled | PROVEN | Ctrl+C and `jarvis stop` runs, `turns` rows 4-5 |
| Cancel token reaches a running tool | CHECKED | `test_cancel_reaches_a_running_tool` (fake adapter over real ACP stdio; no long real tool in the proof) |
| Model: opus when asked / after two failed turns; haiku at >= 80% for simple requests, in its own quick conversation | CHECKED | `test_model_choice`, `test_opus_when_asked_and_after_two_failures`, `test_quota_over_80_sends_simple_requests_to_haiku` |
| Quota: quota_status + quota_status_update, `Quota`, QuotaUpdate event, warn over 95% and when back | PROVEN (48-50% read live) / CHECKED (thresholds) | status row; `test_quota_*` |
| 10 s without answer -> warn and retry (never after a tool ran) | CHECKED | `test_silence_warns_and_retries`, `test_silence_twice_fails_with_a_fix`, `test_no_retry_after_a_tool_already_ran` |
| Adapter died -> reopen within 3 s, resume with a summary | CHECKED (fake process really killed) | `test_adapter_death_reconnects_and_resumes`, `test_adapter_killed_between_requests_reopens_within_3s` |
| Login expired -> error with `claude auth login`; works again after login, no restart | PROVEN (fake adapter, daemon + CLI) | run above; `test_logged_out_says_how_to_fix`, `test_login_again_works_without_restarting` |
| `submit` failures reach the caller (voice/schedule/offer say what + fix) | CHECKED | `test_submit_raises_the_error_and_accepts_a_plain_origin` |
| One-shots run with the external-text mark | CHECKED | `test_review_oneshot_carries_the_external_text_mark` |
| Adapter logs kept 7 days | PROVEN (day file written) / CHECKED (purge) | `ls` above; `test_adapter_logs_keep_7_days` |
| Quota exceeded (-32003) -> error with the reset time | CHECKED | `test_quota_exceeded_fails_with_a_fix` |
| turns rows (origin, request, answer, model, trips, state) | PROVEN | rows above |
| Per-stage timings | PROVEN (log + done.data) / stored per request: NOT DONE | needs the memory migration (request 6); deviation listed in request 4 |
| Status row Claude (model, ready, % of plan), doctor checks | PROVEN | status output above |
| `stop` stays fast | PROVEN | 53-60 ms |

## Notes and risks

- The conversation persists (plan: only look and review use `persistSession: false`), so the
  proof left transcripts under `~/.claude/projects/-tmp-core-real-state-claude/` and a `memory`
  folder under `-tmp-core-real-look-state-claude/`. They hold only the proof prompts; delete them
  when convenient.
- First sentence is about 0.3 s over the plan's 1.0 s Claude budget with sonnet; the 1.2 s
  "working" earcon (voice owner) will fire on most requests.
- A long `<show>` block is shown only when it closes (or at cancel/end): in turn 4 nothing
  appeared in 4 s because the model was writing a list inside `<show>`.
- The 10 s silence watchdog pauses while any tool runs; a slow cold start with no update for
  10 s would trigger one retry.

## Wave 3 follow-ups (2026-12-28)

Real channel: daemon + `jarvis` CLI + fake adapter over real ACP stdio, with the real policy
and memory subsystems (no real Claude prompt used in this pass).

```
$ export JARVIS_HOME=/tmp/core-w3 JARVIS_SUBSYSTEMS=core,policy,memory LANG=en_US.UTF-8 \
    JARVIS_ACP_ADAPTER=".venv/bin/python tests/unit/core/fake_adapter.py /tmp/core-w3/fake.jsonl"
$ jarvis --json 'TOOL recall {"query": "designer"}' | tail -1
{"ev": "done", "state": "done", "data": {"turn_id": 2, ..., "timings": {"wait": 0.0, "context": 0.002,
 "sources": {"memory": 0.0017}, ..., "first_text": 0.054, "first_say": 0.068, "trips": 2, "total": 0.105}}}
$ sqlite3 (read-only) /tmp/core-w3/data/jarvis.db
schema_version 3
turns:   (2, 'cli', 'done', 2, '{"wait": 0.0, "context": 0.002, "sources": {"memory": 0.0017}, ...,
          "trips": 2, "total": 0.105}')
actions: (2, 'recall', None, 'read', 'auto', 'mode:balanced', 1, 'recall designer')
$ jarvis 'CONTEXT a Ana é designer?'
Here it is.
now: Mon 28 Dec 2026, 18:57 | language: en | mode: balanced      # mode from PolicyQueries
---
CONTEXT a Ana é designer?
```

| Item | Status | Evidence |
|---|---|---|
| `submit(language=, approved=)`; tool calls under `approving(token)`, token never in prompt | CHECKED | `test_submit_carries_language_and_the_list_token_out_of_band` (fake adapter over real ACP; `submit` has no CLI path) |
| `TurnResult.outcomes` (one `ToolOutcome` per policy `actions` row; MCP server from `app` or the summary) | CHECKED | `test_outcomes_come_from_the_policy_log` (real `Engine`), `test_mcp_outcome_names_the_server`; the rows it reads were seen live above |
| `submit` asks through `ctx.ask_channel(req)`; CLI from a Jarvis terminal gets `NoAskChannel` | CHECKED | `test_submit_asks_through_the_channel_registered_for_its_origin`, `test_cli_request_from_a_jarvis_terminal_gets_no_questions` |
| `RequestDone(trips=...)` | CHECKED | `test_request_done_carries_trips_and_the_turn_keeps_its_timings` |
| Per-stage timings stored in `turns.timings` (migration 0003) | PROVEN | `turns` rows above |
| `PolicyQueries` for app permission and mode; state shortcut deleted | PROVEN (mode line above, real engine of the working tree) / CHECKED (`test_context_with_the_real_policy_engine`) | policy's `PolicyQueries` methods were not committed yet when this ran |
| `backends.mcp`/`.brain` read directly; `memory.context_block(text, app=site or app)` | PROVEN (memory source timed in the live turn) / CHECKED (lines and rules merge) | `test_context_block_has_window_memories_and_offer`, `test_rules_md_joins_the_memory_rules_line` |
| `ActiveWindowChanged.site` for policy, `rules_for(site=)` and memory | CHECKED | `test_site_reaches_policy_rules_and_memory` |
| Voice pause holds the next tool step; stop cancels it without running it | CHECKED | `test_voice_pause_holds_the_next_tool_step_until_resumed`, `test_stop_during_a_voice_pause_cancels_without_running_the_step`; the held call counts as a tool in flight, so the 10 s silence watchdog does not fire |
| CLI request born while locked waits for the unlock; stop drops it | CHECKED | `test_cli_request_waits_for_the_unlock`, `test_stop_drops_a_request_waiting_for_the_unlock` (no lock in the live run: only watch posts `ScreenLocked`, and the real desktop was not touched) |
| External-text mark on for accepted-offer turns | CHECKED | `test_accepted_offer_turn_has_the_external_text_mark` |
| L2 `WatchFor` from core | NOT DONE | needs a tool path (contract change); see requests/watch.md |
| Core never runs `ReminderDue.do` | CHECKED | `test_core_never_runs_a_reminder` |
| O7 `listening to <app> (a meeting)` line while a capture runs | CHECKED | `test_listening_line_while_a_capture_runs`, `test_listening_line_asks_for_written_answers`; shortcut by event class name until a shared `ListenChanged` (requests/core.md 17) |
| Title decision (user): no external-text mark from titles | kept as built | docstring of `core/context.py`; requests/core.md 16 |

```
$ uv run pytest tests/unit/core tests/test_import_boundaries.py tests/contract tests/unit/test_prompts.py -q
98 passed in 53.29s
$ uv run ruff check src/linux_jarvis/core src/linux_jarvis/prompts tests/unit/core   -> All checks passed!
$ uv run ruff format --check src/linux_jarvis/core tests/unit/core                  -> 20 files already formatted
$ uv run pyright src/linux_jarvis/core tests/unit/core                              -> 0 errors, 0 warnings
$ uv run pytest tests/unit/capture tests/unit/watch tests/unit/schedule tests/unit/memory tests/unit/test_daemon.py -q
287 passed, 1 xfailed   # capture's O6 xfail stays: policy item 2 (meeting grant) is open
```

Risks:
- Core's memory lines now depend on memory's `context_block`; with memory off there are no
  memories, recipes or app notes in the context (no local fallback).
- App notes and rules key on the site when desktop knows it, so a browser's own app notes
  ("firefox") do not show while a site is known.
- Until policy commits its `PolicyQueries` methods, a HEAD-only build shows no window title
  and no mode (privacy-safe: the title stays out).
- Every accepted-offer turn (watch and capture) runs with the external-text mark: sends and
  changes in it ask even in auto mode, unless a meeting list grant covers them.
