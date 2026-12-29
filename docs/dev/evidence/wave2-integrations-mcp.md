# Wave 2: integrations-mcp (K08: R1-R4)

Scratch daemon for every run, never the user's keyring (`fail` backend: any write would raise):

```sh
export JARVIS_HOME=/tmp/integrations-mcp-home JARVIS_SUBSYSTEMS=integrations.mcp \
       PYTHON_KEYRING_BACKEND=keyring.backends.fail.Keyring LANG=en_US.UTF-8
```

Real Claude calls: 0. Real MCP servers touched: Context7 only (read-only, no token). None of
ProjPro, Stripe, workspace, Nautilus, uxkin, rea, firefox or Playwright was enabled or called.

## Status per requirement

| Code | Status | Evidence |
|---|---|---|
| R1 import from Claude Code, ask which to turn on | PARTIAL | backend PROVEN through the daemon socket (real `~/.claude.json` names; Context7 turned on with a driver that answers like the terminal); the real `jarvis mcp import` only lists and never asks: blocked on foundation request 1; tokens → keyring CHECKED (fake keyring) |
| R2 decide per action | PROVEN | real Context7 call classified `read` (by its `readOnlyHint`) and allowed; fake stdio Plane: `list` passes, `delete` asked and refused, new action `sensitive`; pay/refund/give access/delete for good → `user_only` CHECKED (unit) |
| R3 rules, only tighten | PROVEN | `jarvis rules` with a fake editor; `rules add` after a yes; `rules show` = rules.md + rules/context7.md |
| R4 server down: warn, retry, keep going | PROVEN | dead server: 3 tries at +1 s and +2 s, warning in status/doctor, Context7 still ✓; a stdio server killed between calls shows ✗ at once and comes back on its own (fix pass below) |
| Status row `✓ name / ✗ name (fix)` | PROVEN | `jarvis status` below |
| Socket commands `mcp`, `rules` | PROVEN | below |
| Interactive `jarvis mcp import` from the real CLI | NOT DONE | CLI is foundation's and ignores `ask` (request 1); proved with a driver that speaks the same protocol |
| Tokens from the keyring at connect | CHECKED | `test_token_comes_from_the_keyring` (fake keyring, real stdio server receives the value); not proven against the Ubuntu keyring on purpose (no real tokens) |

## R1: names from the real `~/.claude.json`

```
$ uv run jarvis
● On.
$ uv run jarvis mcp
No MCP servers yet. Bring yours from Claude Code with: jarvis mcp import
$ uv run jarvis mcp import          # the current CLI cannot answer questions: list only
Found 9 MCP servers in Claude Code: rea, Nautilus, Playwright, Context7, ProjPro, firefox, uxkin, workspace, stripe
Turn one on with: jarvis mcp import <name>
```

Turning Context7 on, answering like the terminal will (`tty=true`, answers "yes"):

```
$ uv run python -m tests.unit.mcp.proof_mcp ask import Context7
  ✓ 'Context7' answered with 2 tools
? Let the 2 actions of 'Context7' that only read run without asking?  -> yes
done Turned on: Context7.
'Context7': 2 read-only actions run without asking; everything else follows the mode.
$ cat $JARVIS_HOME/config/mcp.json
{"mcpServers": {"Context7": {"type": "http", "url": "https://mcp.context7.com/mcp"}}}
$ stat -c '%a %n' config/mcp.json config/mcp-actions.json
600 .../mcp.json
600 .../mcp-actions.json
$ cat config/mcp-actions.json
{"version": 1, "servers": {"Context7": {"resolve-library-id": "read", "query-docs": "read"}}}
```

Off / on / unknown name:

```
$ uv run jarvis mcp off Context7
  – Context7
'Context7' is off.
$ uv run jarvis mcp on Context7
  ✓ Context7
'Context7' is on.
$ uv run jarvis mcp on ghost        # exit 1
What happened: There is no MCP server called 'ghost'.
How to fix: See the names with: jarvis mcp
```

## R2: a real read call (Context7) through `call_tool` with a policy stub

`StubPolicy(allow={read})`, the scratch home above:

```
$ uv run python -m tests.unit.mcp.proof_mcp context7
servers: [('Context7', True, 2)]
tools: ['resolve-library-id', 'query-docs']
action: read | Context7: resolve-library-id (libraryName=httpx, query=async HTTP client in Python)
ok: True | external_text: True
text: Available Libraries: /  / - Title: HTTPX / - Context7-compatible library ID: /encode/httpx / ...
```

## R2: Plane-style `action` argument (local fake stdio server, tests/unit/mcp/fake_plane_server.py)

```
$ uv run python -m tests.unit.mcp.proof_mcp plane
import: 'plane': 2 ações de leitura rodam sem perguntar; o resto segue o modo.
list   -> read         ok=True 'JAR-1 write the tests\nJAR-2 ship 0.1'
delete -> send_change  ok=False reason='permissions are not set up yet, so nothing is allowed'
new action -> sensitive ok=False
asked: 'plane: work_items delete (id=JAR-1)' fields={'MCP': 'plane', 'Tool': 'work_items', 'Ação': 'delete', 'id': 'JAR-1'} -> no; ok=False 'the user said no'
still there: ['JAR-1 write the tests', 'JAR-2 ship 0.1'] | records: ['refused', 'auto']
```

(Run in a pt shell: the "Ação" label and the import line are the Portuguese strings.)

## R4 and the status row: a server that is down

Added `"deadhost": {"type": "http", "url": "http://127.0.0.1:9/mcp"}` to mcp.json by hand:

```
$ time uv run jarvis mcp on deadhost
  ✓ Context7
  ✓ deadhost                        # CLI marks "on", not "up": request 2
'deadhost' is on.
'deadhost' did not answer after 3 tries: ConnectionClosedError: HTTP request failed: ConnectError
Check the server with: jarvis mcp on deadhost. Jarvis keeps working without it.
3,743 total
$ uv run jarvis status
  MCPs        ! ✓ Context7  ✗ deadhost (jarvis mcp on deadhost)
$ uv run jarvis doctor
  ✓ MCP server Context7
  ✗ MCP server deadhost
      'deadhost' did not answer after 3 tries: ConnectionClosedError: HTTP request failed: ConnectError
$ grep deadhost state/log/daemon.jsonl      # growing wait: +1 s, +2 s
{"at": 1798489478.232, ... "connect failed (try 1/3) ..."}
{"at": 1798489479.241, ... "connect failed (try 2/3) ..."}
{"at": 1798489481.251, ... "connect failed (try 3/3) ..."}
```

The first run of this found a bug (`KeyError` when turning on a server just added by hand; the
status row did not notice the edit). Fixed; `test_hand_added_server_can_be_turned_on` covers it.

## R3: rules

```
$ EDITOR=/tmp/integrations-mcp-fake-editor uv run jarvis rules
fake editor opened: /tmp/integrations-mcp-home/config/rules.md
Created /tmp/integrations-mcp-home/config/rules.md
$ echo "- Search Context7 before answering about a library." > config/rules/context7.md
$ uv run python -m tests.unit.mcp.proof_mcp rule "nada de reunião na sexta à tarde"
? Save this rule?  -> yes
done Saved the rule in /tmp/integrations-mcp-home/config/rules.md.
$ python -c "print(protocol.call('rules', action='show')['text'])"
# The user's rules
These rules come from the user. They can only make limits stricter; they never allow what the permissions do not allow.

- Tasks live in Plane.
- nada de reunião na sexta à tarde

## Rules for context7 (rules/context7.md)
- Search Context7 before answering about a library.
$ ls -l config/rules.md
.rw------- 124 ... rules.md
```

## Checks

```
$ uv run pytest tests/unit/mcp tests/test_import_boundaries.py tests/contract -q
55 passed in 19.38s
$ uv run ruff check src/linux_jarvis/integrations/mcp tests/unit/mcp && uv run ruff format --check ...
All checks passed!  20 files already formatted
$ uv run pyright src/linux_jarvis/integrations/mcp tests/unit/mcp
0 errors, 0 warnings, 0 informations
```

## Deviations and shortcuts

- Turned-off servers keep their entry in mcp.json with `"disabled": true` (Claude Code's format
  has no such key; Claude Code ignores unknown keys).
- What the user approved lives in `~/.config/jarvis/mcp-actions.json`, not in mcp.json, so
  mcp.json stays in Claude Code's format.
- A server turned on without the read approval (hand-written mcp.json, or a client that cannot
  ask) gets a snapshot with reading not approved: every action follows the mode.
- After three failed tries, calls fail at once for 60 s (`PAUSE_AFTER_DOWN`) instead of costing
  every request another 30 s. `jarvis mcp on`, the next call after the pause and the background
  loop (every 60 s) try again.
- A change whose connection breaks after it was sent is not repeated ("it may or may not have
  happened"); only reads are resent.
- SSE servers are refused with a fix (stdio and streamable HTTP only, as the task asked).
- Token detection is by name and shape: header values always go to the keyring; env values
  unless the name is plainly a setting (URL, SLUG, LOG_LEVEL...); `--token x` and long opaque
  arguments; secret query parameters and URL passwords.

## Fix pass (independent review)

| Finding | Result |
|---|---|
| Question dropped arguments after the 6th; `key`/`session` values blanked | fixed: change, sensitive and user-only questions show every argument (`action` no longer counts); reads cap at 6 and add `"+N more": names`; a value is blanked only when it looks like a token or the name is a real secret word (password, token, secret, api key, authorization, cookie, credential, jwt) |
| stdio server dead between calls still `up` | fixed: the read stream is watched; when the server's side closes, the connection task ends with "closed the connection", `up` is False and the next use (or the background loop) reconnects. A change that fails before it was written is retried like a read; only a change already sent is never resent |
| `resolve`, `check`, `query` counted as reads | fixed: removed from READ_WORDS; Context7 still reads through its `readOnlyHint`. The approval question now lists every read name |
| No `user_only` for MCP | fixed: pay, purchase, buy, checkout, refund, charge, payout, transfer, withdraw, grant, share, invite, purge, destroy, wipe, erase, delete + permanently/forever/hard, empty trash → `user_only` (names and `action` values; a read word without a change word keeps `get_refund` a read; annotations cannot lower it) |
| R1 marked PROVEN | fixed: PARTIAL (table above) |
| Missing-token fix pointed to `mcp import` | fixed: points to `secret-tool store ...` then `jarvis mcp on <server>` |
| Hand-added server never connects; no retry on its own; nothing on resume | fixed: `reload()` starts the connection of a new entry; `watch()` tries the down servers again every 60 s; `Resumed` reopens every connection (plan 2662). `… (connecting)` only while it connects |
| No per-server rule in apps.toml | request 7b to policy (needs `Rule` to match `details["server"]`) |
| One try could take 20-30 s | fixed: one 10 s deadline per try (connect + list, or reconnect + call) |
| No regression test for resend safety | fixed: `test_change_that_crashes_mid_call_is_not_resent_read_is`, plus `test_stdio_server_that_dies_between_calls_reconnects` and `test_hand_added_server_connects_on_its_own_and_reconnects`. Mutation check: disabling the stream watch, or resending changes, makes them fail |

Daemon (scratch home above), the fake stdio server added to mcp.json by hand, no `jarvis mcp on`:

```
$ uv run jarvis status | grep MCPs
  MCPs        ✓ Context7  … plane (not connected yet)
$ sleep 3; uv run jarvis status | grep MCPs
  MCPs        ✓ Context7  ✓ plane
$ kill -9 1533521                      # the fake server's process
$ sleep 1; uv run jarvis status | grep MCPs
  MCPs        ! ✓ Context7  ✗ plane (jarvis mcp on plane)
$ uv run jarvis doctor
  ✗ MCP server plane
      'plane' closed the connection (the server stopped).
      Jarvis reconnects on its own. If it keeps stopping, see its log in ~/.local/state/jarvis/log/ ...
17:41:22 ... 17:41:59                  # background loop, no command
  MCPs        ✓ Context7  ✓ plane      # new pid 1537594
$ uv run jarvis quit                   # the child process ends with the daemon
```

Real Context7 after the word-list change (read through `readOnlyHint`):

```
$ uv run python -m tests.unit.mcp.proof_mcp context7
action: read | Context7: resolve-library-id (libraryName=httpx, query=async HTTP client in Python)
ok: True | external_text: True
live classification: {'resolve-library-id': 'read', 'query-docs': 'read'}
```

Checks after the fix pass:

```
$ uv run pytest tests/unit/mcp tests/test_import_boundaries.py tests/contract -q
61 passed in 26.29s
$ uv run ruff check ... && uv run ruff format --check ...   All checks passed!  20 files already formatted
$ uv run pyright src/linux_jarvis/integrations/mcp tests/unit/mcp   0 errors, 0 warnings, 0 informations
```

Limits left: an HTTP server that refuses the connection mid-change still says "may or may not
have happened" (the SDK turns the network error into a plain error answer, so "not sent" cannot
be told apart); the background loop has a fixed 60 s interval (marked `shortcut:` in `watch`).

## Wave 3 follow-ups

| Item | Status | What |
|---|---|---|
| requests/integrations-mcp.md 4: `paths.mcp_actions_file` | CHECKED | `backend.ACTIONS_FILE` removed; `McpManager.approvals` uses `paths.mcp_actions_file` (same file name, so an existing `mcp-actions.json` keeps working). Real `Paths` run below; the test pins the path |
| requests/capture.md "To integrations-mcp": `app=server` | CHECKED (declined as asked, key kept) | MCP `Action`s keep `app=None`, `site=None` (no app-permission table for servers); `details["server"]`, `details["mcp_tool"]`, `details["action"]` stay on every MCP action for policy's rule 7b and the meeting grant per item. Answer written under that section in capture.md; 7b in integrations-mcp.md now names the grant match (item `app` == step `details["server"]`). Policy has not built the server match yet: not proven end to end |

Real `Paths` (scratch home), the manager writes the approvals file where `paths` says:

```
$ JARVIS_HOME=/tmp/jarvis-w3-mcp uv run python -c "... m=McpManager(resolve(), policy=lambda: None); m.approvals.set('demo', {'search': 'read'}) ..."
/tmp/jarvis-w3-mcp/config/mcp-actions.json True
{   "version": 1,   "servers": {     "demo": {       "search": "read"     }   } }
```

New asserts in `test_list_passes_delete_is_asked`
(`tests/unit/mcp/test_backend.py`): `action.app is None and action.site is None`,
`mgr.approvals.path == mgr.paths.mcp_actions_file`.

Checks:

```
$ uv run pytest -q tests/unit/mcp tests/test_import_boundaries.py tests/contract
62 passed in 27.11s
$ uv run ruff check src/linux_jarvis/integrations/mcp tests/unit/mcp       All checks passed!
$ uv run ruff format --check src/linux_jarvis/integrations/mcp tests/unit/mcp   20 files already formatted
$ uv run pyright src/linux_jarvis/integrations/mcp tests/unit/mcp          0 errors, 0 warnings, 0 informations
```
