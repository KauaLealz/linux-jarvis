"""Core: one request at a time, from start to end (K03: I2, C6).

service.py (subsystem: ``ask`` command, slot ``brain``, status row ``claude``),
turn.py (request cycle, one at a time, cancel, retries, ``turns`` rows; plan 1587-1667),
brain.py (ACP connection to claude-agent-acp, sessions conversation/look/review, quota,
reconnect; plan 1668-1744, 2621-2635), bridge.py (MCP-over-ACP: the 11 tools and the user's
MCP servers), context.py (the context block, plan 1707-1725), stream.py (sentences and
<show> blocks), models.py (model choice and quota thresholds), adapter.py (where the adapter
and Claude Code live, the child's environment), store.py (``turns`` table), strings.py.
Prompts live in linux_jarvis/prompts.
events.py and api.py are shared contracts (owner: foundation, K02).
Owner: core (K03).
"""
