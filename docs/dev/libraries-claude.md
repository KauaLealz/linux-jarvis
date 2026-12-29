# Driving Claude Code from jarvisd over ACP

Verified on 2026-12-28 on the target machine (Ubuntu 26.04, Python 3.14.4, Claude Code 2.1.353,
Team subscription login). Scratch work lives in `/tmp/jarvis-research-claude` (probe scripts in
`scripts/`, sources in `src/`). "Verified" means it ran here; "source" means read in the pinned
release's code or docs and not run.

## Pinned versions

| Piece | Version | Where |
|---|---|---|
| ACP adapter | `claude-agent-acp` 0.120.1 (latest, 2026-12-26) | GitHub release `agentclientprotocol/claude-agent-acp` v0.120.1, asset `claude-agent-acp-linux-x64.tar.gz` (also `-musl`, arm64). npm: `@agentclientprotocol/claude-agent-acp@0.120.1` |
| Claude Agent SDK inside it | `@anthropic-ai/claude-agent-sdk` 0.3.355 | adapter `package.json` |
| Python ACP SDK | `agent-client-protocol==1.2.0` (import `acp`), protocol v1 | PyPI |
| Python MCP SDK | `mcp==2.4.1` (MCP 2026-07-28) | PyPI |
| Claude Code | must be >= 2.1.327 (`minimumClaudeCodeVersion`). User has 2.1.353; the archive bundles 2.1.355 | |

Do not use `@zed-industries/claude-code-acp` (0.16.2) or `@zed-industries/claude-agent-acp` (0.23.1):
both are the old names and stopped at 2026-11-17.

## 1. The adapter: getting it and launching it

Verified:

- The release archive holds two files: `claude-agent-acp` (a 165 MB Bun-compiled ELF) and `claude`
  (Claude Code 2.1.355, 326 MB). It runs with no Node.js: tested with `PATH=/usr/bin:/bin`, where
  `node` is not found.
- `claude-agent-acp --version` prints `0.120.1`. It has no `--help`. With no arguments it serves ACP
  on stdin and stdout and writes its logs to stderr.
- With `CLAUDE_CODE_EXECUTABLE=~/.local/bin/claude`, it uses the user's Claude Code. With the
  variable unset, it uses the `claude` file next to it. Both reported the same login.

Install step (no Node):

```sh
gh release download v0.120.1 -R agentclientprotocol/claude-agent-acp -p 'claude-agent-acp-linux-x64.tar.gz'
tar -xzf claude-agent-acp-linux-x64.tar.gz -C ~/.local/share/jarvis/acp/   # keep both files together
```

Environment variables (from the source, `src/**/*.ts`):

| Variable | Effect |
|---|---|
| `CLAUDE_CODE_EXECUTABLE` | Path to the Claude Code CLI. Without it, the bundled `claude` is used |
| `CLAUDE_AGENT_ACP_PROTOCOL` | `v1`, `v2` or `auto` (default). The Python SDK speaks v1 |
| `CLAUDE_AGENT_LOGS` | Directory for `agent.log` |
| `CLAUDE_CONFIG_DIR` | Claude config directory (default `~/.claude`) |
| `CLAUDE_MODEL_CONFIG` | JSON `{"availableModels": [...], "modelOverrides": {...}}` |
| `MAX_THINKING_TOKENS`, `CLAUDE_CODE_THINKING_DISPLAY` | Thinking settings |
| `--hide-claude-auth` (flag) | Refuses subscription billing. **Jarvis must not pass it** |

Gotchas:

- The archive is about 244 MB compressed. The installer should check the SHA-256 against the release.
- `--cli` turns the binary into a passthrough to `claude`, which is handy for `doctor` checks.

## 2. Python client: spawn, initialize, sessions, prompt, cancel, close, permissions

Verified end to end (`scripts/e2e.py`, 3 haiku prompts in total):

| Step | Result |
|---|---|
| spawn and `initialize` | 0.24 s; `agentInfo` is `@agentclientprotocol/claude-agent-acp 0.120.1`; `mcpCapabilities` is `{http, sse, acp}` all true; `sessionCapabilities` has `systemPrompt.mode.override`, `close`, `resume`, `fork`, `status`, `title`, `list`, `delete` |
| `session/new` (with one `acp` MCP server) | 0.30 s. It already sends `server/discover` and `tools/list` to the client |
| prompt 1, "Reply with the single word: pong", haiku, effort low | first text chunk after **2.04 s**, done after 2.08 s, text `pong`, `stop_reason=end_turn` |
| prompt 2, call the Jarvis `echo` tool over MCP-over-ACP | first text after 3.09 s (the time includes a `ToolSearch` round, see section 3), reply `echo:hi` |
| prompt 3, cancel after the first chunk | first chunk after **0.55 s** (warm), `session/cancel` to the prompt response took 0.04 s, `stop_reason=cancelled` |
| `session/close` | under 0.01 s. With `persistSession:false`, nothing was written under `~/.claude/projects/` for that folder |

Minimal client (trimmed from `scripts/e2e.py`):

```python
from acp import PROTOCOL_VERSION, Client, spawn_agent_process
from acp.schema import (AcpMcpServer, AgentMessageChunk, AllowedOutcome, DeniedOutcome,
    InitialSessionConfigOption2 as Cfg, RequestPermissionResponse, SystemPrompt, TextContentBlock)

class JarvisClient(Client):
    async def session_update(self, session_id, update, **kw):
        if isinstance(update, AgentMessageChunk) and isinstance(update.content, TextContentBlock):
            ...  # stream update.content.text to TTS/UI
        # other kinds: tool_call, tool_call_update, usage_update, available_commands_update,
        # session_info_update, agent_thought_chunk, plan, current_mode_update, config_option_update

    async def request_permission(self, session_id, tool_call, options, **kw):
        ok = next((o for o in options if o.kind == "allow_once"), None)   # option ids: "allow-once", "reject", ...
        if ok and permission_engine_allows(tool_call):                      # tool_call.raw_input, .title, .kind
            return RequestPermissionResponse(outcome=AllowedOutcome(option_id=ok.option_id))
        return RequestPermissionResponse(outcome=DeniedOutcome())           # outcome "cancelled"

    async def quota_status_update(self, pools, **kw): ...                   # see section 4
    async def mcp_message(self, server_id, request_id, method, params=None,
                          session_id=None, tool_call_id=None, **kw): ...    # see section 3

env = {"CLAUDE_CODE_EXECUTABLE": "/home/<user>/.local/bin/claude"}
async with spawn_agent_process(JarvisClient(), ADAPTER, env=env, cwd=HOME,
                               use_unstable_protocol=True) as (conn, proc):
    await conn.initialize(protocol_version=PROTOCOL_VERSION)
    s = await conn.new_session(
        cwd=HOME,
        mcp_servers=[AcpMcpServer(name="jarvis", server_id="jarvis-tools")],
        system_prompt=SystemPrompt(mode="override", content=[TextContentBlock(type="text", text=BASE_PROMPT)]),
        config_options=[Cfg(config_id="mode", value="default"),
                        Cfg(config_id="model", value="sonnet"), Cfg(config_id="effort", value="low")],
        claudeCode={"options": {          # extra kwargs become params._meta
            "settingSources": [], "persistSession": False, "title": "Jarvis conversation",
            "tools": ["WebSearch", "WebFetch", "ToolSearch"],
            "allowedTools": ["WebSearch", "WebFetch", "mcp__jarvis"]}},
    )
    resp = await conn.prompt(session_id=s.session_id, prompt=[TextContentBlock(type="text", text=ctx_and_request)])
    await conn.cancel(session_id=s.session_id)      # notification; the pending prompt returns stop_reason="cancelled"
    await conn.close_session(session_id=s.session_id)
```

Gotchas:

- Pass `use_unstable_protocol=True`. Without it, `mcp/message` and `quota/status_update` are not
  routed to the client.
- `spawn_agent_process` passes only `HOME LOGNAME PATH SHELL TERM USER` plus `env=`. That is good:
  `ANTHROPIC_API_KEY` and the `CLAUDECODE`/`CLAUDE_CODE_*` variables of a parent Claude session never
  reach the child (see section 5).
- `conn.prompt()` waits until all `session/update` notifications of the turn are delivered, then
  returns. Run it as a task so a cancel can arrive while it waits.
- Extension notifications arrive in `ext_notification` **without the leading underscore**: the
  adapter's `_claude/sdkMessage` arrives as `claude/sdkMessage`, with the payload under `params["message"]`.
- A client that does not implement `auth_status_update` gets `auth/status_update` in `ext_notification`.
- The session's permission mode comes from the user's `~/.claude/settings.json` (`defaultMode`),
  **even with `settingSources: []`**. The adapter's own settings reader ignores that option. On this
  machine the session opened in `auto`, so the `echo` call ran with no `session/request_permission`.
  `_meta.claudeCode.options.permissionMode` is ignored on purpose. Set `config_options` `mode=default`
  at `session/new` (verified: the session then opened in `default`) or call `set_session_mode` later.
  Modes on offer: `default, acceptEdits, plan, auto, bypassPermissions` (there is no `dontAsk`).
- The adapter still applies the cwd's `.claude/settings*.json` and runs its hooks (README, "Trusted
  folders"). For the conversation session, use a cwd Jarvis controls, not a project folder.

## 3. Jarvis's own tools: MCP-over-ACP works, use it

Verified: `"type": "acp"` MCP servers are supported (`mcpCapabilities.acp = true`). The adapter
starts a 127.0.0.1 HTTP endpoint for each one and sends every MCP request to the client as an
`mcp/message` request on the same ACP connection. These were seen in order: `server/discover` and
`tools/list` during `session/new` with no `sessionId`, then `tools/call` with the session id and a
`tool_call_id` equal to the ACP tool call id. No separate MCP server, socket or port is needed in
jarvisd.

The protocol is MCP **2026-07-28**, which is stateless: no `initialize`, and every request carries
`_meta["io.modelcontextprotocol/protocolVersion"]`. Use `mcp.server.mcpserver.MCPServer` to
declare tools and bridge three methods by hand:

```python
from acp import McpErrorResponse, McpError, McpResultResponse
from mcp.server.mcpserver import MCPServer

tools = MCPServer("jarvis")

@tools.tool(meta={"anthropic/alwaysLoad": True})   # keep it out of ToolSearch deferral (not verified live)
def echo(message: str) -> str:
    return f"echo:{message}"

async def mcp_message(self, server_id, request_id, method, params=None, session_id=None, tool_call_id=None, **kw):
    if method == "server/discover":
        return McpResultResponse(result={"supportedVersions": ["2026-07-28"], "capabilities": {"tools": {}},
                                         "serverInfo": {"name": "jarvis", "version": VERSION}})
    if method == "tools/list":
        return McpResultResponse(result={"tools": [t.model_dump(mode="json", by_alias=True, exclude_none=True)
                                                   for t in await tools.list_tools()]})
    if method == "tools/call":   # session_id/tool_call_id say which session asked: check them in the permission engine
        r = await tools.call_tool(params["name"], params.get("arguments") or {})
        return McpResultResponse(result=r.model_dump(mode="json", by_alias=True, exclude_none=True))
    return McpErrorResponse(error=McpError(code=-32601, message="Method not found"))
```

Gotchas:

- Claude Code names the tools `mcp__<server name>__<tool>`, so `mcp__jarvis__echo`. Use
  `allowedTools: ["mcp__jarvis"]` so they skip `session/request_permission`. Jarvis's own
  permission engine runs inside `tools/call` anyway.
- By default the MCP tools are **deferred behind ToolSearch**: in prompt 2 the model first called
  `ToolSearch` to load `echo`, which cost one extra round. For the 11 core tools, set
  `_meta["anthropic/alwaysLoad"] = true` on each tool (SDK docs: "except a tool the server itself
  lists with _meta anthropic/alwaysLoad set to false"). Not verified live, because of the prompt budget.
- Send progress with `conn.notify_mcp(server_id=..., request_id=..., method="notifications/progress", ...)`.
  The Claude Code tool timeout is a wall clock and progress does not extend it (default
  `MCP_TOOL_TIMEOUT`).
- `server_id` must be unique on the connection. The ACP SDK docs recommend one id per session when
  the tools depend on the session (for example `jarvis-<kind>-<n>`).

## 4. Adapter options: what exists and the exact field names

Everything under `params._meta.claudeCode.options` is spread into the Claude Agent SDK `Options`.
The adapter overrides `cwd`, `includePartialMessages`, `permissionMode`, `canUseTool` and
`executable`. It merges `hooks`, `mcpServers` and `disallowedTools`.

| Plan item | Exists? | Exact mechanism | Evidence |
|---|---|---|---|
| systemPrompt override | yes | ACP `session/new` field `systemPrompt: {mode:"override", content:[{type:"text",text}]}` (Python `system_prompt=SystemPrompt(...)`). Legacy alternative: `_meta.systemPrompt` as a string | verified (capability advertised, session ran) |
| settingSources empty | yes | `_meta.claudeCode.options.settingSources: []`. Gotcha: the permission mode still comes from user settings (section 2) | verified (accepted); the CLI-side effect comes from the source |
| only WebSearch, WebFetch, ToolSearch | yes | `options.tools: ["WebSearch","WebFetch","ToolSearch"]` (the built-in base set) plus `allowedTools` for no prompts. `ToolSearch` is in `BUILTIN_TOOL_NAMES` | ToolSearch was used live. The rest of the restriction comes from the SDK types; the init tool list was not captured |
| session title | yes | `options.title: "..."`. The SDK says it "skips automatic title generation". `session/set_title` exists too | verified: `session_title_changed` came right after `session/new`, before any prompt |
| persistSession:false | yes | `options.persistSession: false`, then `session/close` | verified: no transcript on disk |
| model choice | yes | config option `model` with values `default, opus, sonnet, haiku, fable` and full ids. Set it at `session/new` (`config_options`) or with `set_config_option(config_id="model", value="haiku")` between turns. `options.model` works as well | verified. Today `sonnet` means Sonnet 5.5, `haiku` Haiku 5.5, `opus` Opus 5.5 (the plan says 5.6) |
| effort | yes | config option `effort`: `default, low, medium, high, xhigh, max`; also `options.effort` | verified: `effort=low` accepted with haiku |
| quota/status, quota/status_update | yes | `await conn.quota_status()` and the `quota_status_update(pools)` callback. Pool `plan` has meters `five_hour` and `seven_day`; also `seven_day_<model>` and `extra_usage`. Fields: `meter.used_percent` (0 to 100, one decimal) and `meter.resets_at` (aware datetime) | verified: an update arrived right after `session/new` and after each turn (18.7% then 18.8%) |
| quota exceeded | yes | a turn the rate limit rejects fails with JSON-RPC `-32003` | source (`quota-status.ts`) |

For the 80% and 95% thresholds, read `max(m.used_percent for m in plan_pool.meters)` and the
`resets_at` of the meter that hit the limit.

## 5. Subscription, not API key

Verified with a fake `ANTHROPIC_API_KEY` exported in the parent (`scripts/auth.py`, no prompt):

- Default `spawn_agent_process` env: `auth_status` gives `authenticated`, `Claude Team`, kind
  `account`. The key is not forwarded.
- Forwarding the key on purpose (`env={"ANTHROPIC_API_KEY": ...}`): `Anthropic API key`, kind
  `api_key`. So the key would win, and Jarvis must never put it, `ANTHROPIC_AUTH_TOKEN` or
  `CLAUDE_CODE_OAUTH_TOKEN` in `env=`.
- The bundled `claude` (no `CLAUDE_CODE_EXECUTABLE`) also gave `Claude Team` / `account`.
- At startup, check `(await conn.auth_status()).accounts[0].field_meta["claudeCode"]["kind"] == "account"`
  and refuse to run (or warn) otherwise. `settingSources: []` also keeps a user `apiKeyHelper` out
  of the CLI. The adapter's own settings reader still reads it, but only for display.

## 6. Claude Code hooks for code delegation (`claude --settings`)

Verified from `claude --help` (2.1.353): `--settings <file-or-json>` means "Settings file or JSON
string to load more settings from". It adds to the user's settings, so the user's own permissions,
MCPs and mode still apply, as the plan wants. `Stop`, `Notification` and `PermissionRequest` are in
the SDK's `HOOK_EVENTS` (0.3.355). Field names come from the SDK types and code.claude.com/docs/en/hooks:

```json
{"hooks": {
  "Stop":              [{"hooks": [{"type": "command", "command": "jarvis _hook stop"}]}],
  "Notification":      [{"matcher": "permission_prompt|idle_prompt", "hooks": [{"type": "command", "command": "jarvis _hook notification"}]}],
  "PermissionRequest": [{"matcher": "*", "hooks": [{"type": "command", "command": "jarvis _hook permission", "timeout": 600}]}]
}}
```

Launch: `claude --settings "$(cat /run/user/$UID/jarvis/cc-hooks.json)" "<prompt>"` inside the tmux pane.

Stdin JSON. Every event has `session_id`, `transcript_path`, `cwd`, `hook_event_name`, and
optionally `permission_mode`, `model` and `effort.level`. Then, per event:

- `Stop`: `stop_hook_active` (bool), `last_assistant_message` (the final text; use this, not the
  transcript), `background_tasks[]`, `session_crons[]`.
- `Notification`: `message`, `title?`, `notification_type` (`permission_prompt`, `idle_prompt`, ...).
- `PermissionRequest`: `tool_name`, `tool_input` (for example `{"command": "...", "description": "..."}`),
  `permission_suggestions?`, `mcp_server?`.

The `PermissionRequest` answer goes to stdout, exit code 0:

```json
{"hookSpecificOutput": {"hookEventName": "PermissionRequest",
  "decision": {"behavior": "allow"}}}
{"hookSpecificOutput": {"hookEventName": "PermissionRequest",
  "decision": {"behavior": "deny", "message": "Denied by the user in Jarvis", "interrupt": false}}}
```

`allow` can also carry `updatedInput` (it replaces the whole input) and `updatedPermissions`. A hook
cannot approve something a deny rule refuses. If the hook prints nothing, Claude Code falls back to
its normal dialog. The default timeout for command hooks is 600 s. On a timeout the output is
discarded and no decision is made, so the normal dialog shows.

## Claims I could not verify

- Hooks at runtime: none of the three hooks was fired live (each needs a real Claude Code turn, and
  the 3-prompt budget went to items 2 to 5). It is also not verified whether the TUI dialog shows
  while a `PermissionRequest` hook is still waiting.
- `_meta["anthropic/alwaysLoad"]` on MCP-over-ACP tools stopping ToolSearch deferral.
- The `tools` restriction in full: the `system/init` message, which lists the active tools, only
  comes with a prompt. I captured it in no run, because of the underscore-stripping gotcha found too late.
- The `session/request_permission` round trip. The live session ran in `auto` mode, so no request
  came. The shape (`allow-once` and `reject` option ids, `AllowedOutcome`/`DeniedOutcome`) comes
  from the adapter's test fixtures and the Python schema.
- The plan's "30 looks without close used more than 4 GB" and "time to first sentence 1.0 s".
  Measured: haiku gave its first chunk after 2.04 s cold (first prompt of a session) and 0.55 s
  warm. A cold prompt goes over the 1.2 s "working" earcon threshold.
- The plan's model names (Sonnet 5.6, Opus 5.6): the account currently offers Sonnet 5.5, Opus 5.5
  and Haiku 5.5 under the aliases. Always use the aliases.
- Quota `-32003` on exhaustion: read in the source only.
