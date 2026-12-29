"""The user's MCP servers (mcp.json, tokens in the keyring, per-action permission) and rules
(rules.md, rules/<name>.md). K08; R1-R4. Plan 955-1005, 2424-2463, 2605, 2660.
Owner: integrations-mcp.

* api.py      - the contract (foundation).
* service.py  - the subsystem: ``mcp`` backend slot, ``mcp`` and ``rules`` socket commands, status row.
* backend.py  - McpManager: servers, list_tools, call_tool (classify -> policy -> call -> record).
* client.py   - one MCP client connection per server (stdio, streamable HTTP), 10 s timeout, 3 tries (R4).
* classify.py - read / send_change / sensitive per tool and per ``action`` value; mcp-actions.json (R2).
* config.py   - mcp.json in Claude Code's format, ${VAR} references, keyring, ~/.claude.json import (R1).
* manage.py   - ``jarvis mcp`` list / import / on / off and the read approval.
* rules.py    - rules_for and create_rule (R3).
* strings.py  - en/pt strings.
"""
