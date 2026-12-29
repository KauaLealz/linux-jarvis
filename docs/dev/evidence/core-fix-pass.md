# Core fix pass after the acceptance run

Claude Code 2.1.353, real `claude-agent-acp` 0.120.1, `JARVIS_HOME=/tmp/core-fix-home`.

## claude.ai connectors kept out of Jarvis sessions

Acceptance task 1 showed Claude trying `mcp__claude_ai_Google_Drive__search_files` (core denied
it). The plan offers only WebSearch, WebFetch, ToolSearch, the Jarvis tools and the user's
servers proxied by Jarvis (plan 1693-1705).

Mechanism (code.claude.com/docs/en/env-vars and settings-reference, read through Context7):
`ENABLE_CLAUDEAI_MCP_SERVERS=false` stops Claude Code fetching claude.ai connectors, and no
settings file can turn them back on. `strictMcpConfig: true` (SDK option, CLI
`--strict-mcp-config`) keeps only the servers passed in `session/new`. Core now sets both
(`core/adapter.py` `adapter_env`, `core/brain.py` `open_session`). The permission handler still
refuses any tool of an undeclared server.

```
$ claude mcp list | grep -c '^claude.ai'                               # user's account
22   (Google Drive, Gmail, Google Calendar, Slack, ... "Connected" or "Needs authentication")
$ ENABLE_CLAUDEAI_MCP_SERVERS=false claude mcp list | grep -c '^claude.ai'
0
```

One session opened through `AcpBrain` (no prompt), then the Claude Code process under the
adapter read from `/proc`:

```
2211913 /home/user/.local/bin/claude  --strict-mcp-config: True  [ENABLE_CLAUDEAI_MCP_SERVERS=false]
```

A real haiku session asked for its tools listed `ToolSearch`, `WebFetch`, `WebSearch` and the
11 `mcp__jarvis__*` tools, nothing else. A ToolSearch for "google drive files search" found
none. Checked, not proved by contrast: the same search without the variable also found none
in a fresh session (connectors load in the background), so the `/proc` and `claude mcp list`
lines above are the proof.

## Forget, quota back, secret filter

Fake adapter tests, `uv run pytest tests/unit/core -q`: 82 passed. New:
`test_a_forget_drops_the_conversations_without_a_recap`,
`test_a_forget_while_idle_reopens_the_conversation_at_once`,
`test_quota_back_is_said_when_the_reset_time_passes`,
`test_every_jarvis_tool_result_passes_the_secret_filter`; the conversation-options and
adapter-env tests now also check `persistSession: false`, `strictMcpConfig` and
`ENABLE_CLAUDEAI_MCP_SERVERS`.

## Task 1 search: cause outside core

`grep -r --exclude-dir='.*' needle .` exits 1 even with a match under `./a/`, because GNU grep
also matches the start folder `.` against the pattern; `--exclude-dir='.?*'` finds it.
Reported to shell in `docs/dev/requests/integration.md` ("From core (fix pass 2)").
