# Requests from integrations-mcp (K08)

## Foundation: `cli.py`

1. **`jarvis mcp import` and `jarvis mcp on <name>` must answer questions.** Today `mcp` goes
   through `protocol.call`, which ignores `ask` events and gives up after 30 s. Use the same
   streaming loop as `run_request` (answer `ask` with `_answer_ask`, print `step` events as
   `✓`/`✗` lines, print `done.data.message`) and send `tty=sys.stdout.isatty()` in the request.
   No 30 s cap for these two actions: one connect can take 3 × 10 s + 1 s + 2 s (R4).
   Until then the daemon treats the request as "nobody can answer": `import` only lists the
   names, `import <name>` turns that server on, and reading is not approved (every action
   follows the mode). Proof driver that does what the CLI should: `tests/unit/mcp/proof_mcp.py ask`.
   ```python
   # in build_app().mcp
   if action in ("import", "on"):
       raise typer.Exit(_interactive("mcp", action=action, name=name))  # like run_request, tty=isatty
   ```
2. **List marks.** `jarvis mcp` prints `✓` for every server that is turned on, even one that does
   not answer. Each row in `data["servers"]` has `on`, `up`, `tools`, `error`. Show
   `✓ name (N tools)` when `up`, `✗ name` plus `error` on the next line when `on and not up`, and
   `– name` when off.
3. **`jarvis rules` prints "Created …" after the editor exits** (stdout is not flushed before
   `subprocess.call`). Add `flush=True` to that `print`.

## Foundation: `paths.py` (optional)

4. **Done (wave 3).** `Paths.mcp_actions_file -> config_dir / "mcp-actions.json"` exists;
   `backend.ACTIONS_FILE` is gone and `McpManager` reads and writes `paths.mcp_actions_file`.
   It holds what each server's actions were when the user approved them (no secrets).

## Core (K03)

5. Declare each name in `backends.mcp.servers()` in `session/new` as an ACP MCP server and send
   its `tools/list` and `tools/call` to `list_tools(server)` / `call_tool(server, tool, args, req)`.
   Pass the live `RequestContext`: `call_tool` sets `req.external_text = True` when the server
   answers (plan 2605).
6. Put `backends.mcp.rules_for(app=..., site=..., servers=[...])` right after the base
   instructions on every request (plan 2459-2462). It returns "" when there are no rules.

## Policy (K04)

7. MCP actions arrive as `Action(tool="mcp", category=read|send_change|sensitive|user_only, ...)` with
   `fields = {"MCP": server, "Tool": tool, "Action": action?, <arg>: <value>...}` (secrets as
   `***`) and `details = {"server", "mcp_tool", "action", "args"}`. `app` and `site` are None.
   Balanced mode (plan 985-990): read runs, send_change and sensitive ask.
   `user_only` (pay, refund, give access, delete for good: plan 1862-1866) is never done.
   A change, sensitive or user-only question carries every argument; a read caps at 6 and
   names the rest in a last `"+N more"` field.
7b. **A hard rule for one MCP server in apps.toml** (plan 2459-2462: "o que precisa ser
   garantido vai para apps.toml"). Today `PolicyEngine._rule` matches only
   `rule.matches(tool, app, site, category)`, and MCP actions have `app=None, site=None`, so a
   rule can target every MCP server or none ("never delete in Plane" cannot be written).
   integrations/mcp cannot just set `app="plane"`: that would run the app-permission table
   (a server not in apps.toml is a new app and asks first). Proposal: let `Rule` match an
   optional `server` (read from `action.details["server"]`, already sent on every MCP action),
   e.g. in apps.toml
   ```toml
   [[rules]]
   name = "never delete in Plane"
   tool = "mcp"
   server = "plane"
   category = "send_change"   # or match on details["action"] = "delete"
   effect = "refuse"
   ```
   and in `_rule`: `rule.matches(...) and (rule.server is None or rule.server == action.details.get("server"))`.
   integrations/mcp needs no change for this; the key is `details["server"]` (and
   `details["mcp_tool"]`, `details["action"]` for a finer rule).
   Wave 3 (agreed with capture's request): MCP actions keep `app=None` and `site=None` on
   purpose. The meeting grant (capture's "To policy" item 2) matches the same key: a listed
   item `Action("mcp", ..., app="outline"|"plane")` covers a step whose
   `details["server"]` equals the item's `app` (a test pins `app is None` and
   `details["server"]`).
   **Done (policy, wave 3):** `Rule.server` is matched against `action.details["server"]`.
   apps.toml takes it in `[rules]` (`no-plane = { tool = "mcp", server = "plane", ... }`) and
   in `[[rules]]` entries with a `name`; a `[[rules]]` entry without `name` is reported as a
   problem, never silently ignored. Effects are `ask` or `block` (`allow` has no effect;
   there is no `refuse`). Test: `test_a_rule_can_target_one_mcp_server`.

## Voice (K15-K18)

8. "Jarvis, cria uma regra: …" → `await integrations.mcp.rules.create_rule(paths, text, ask, target=None)`
   (asks "Save this rule?" and appends `- text` to rules.md after a yes; `target="meet"` writes
   rules/meet.md). The socket command `rules` with `action="add", text=...` does the same.
