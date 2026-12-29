"""Tool ``recall``: search memory (plan 1774-1775, 2371-2374). Category: read. Owner: memory (K07)."""

from linux_jarvis.policy.types import Action, Category
from linux_jarvis.tools.result import ToolResult, fail, ok
from linux_jarvis.tools.runtime import authorized, host, long_text, tool


@tool
async def recall(query: str, kind: str = "", limit: int = 6) -> ToolResult:
    """Search memory (facts, profile, corrections, app notes, rules). Returns items
    with id and date."""
    if not query.strip():
        return fail("query is empty", "Pass the words to search for.")
    limit = max(1, min(limit, 50))
    memory = host().backends.memory
    action = Action("recall", Category.READ, f"recall {query}")

    async def perform() -> ToolResult:
        import time

        items = await memory.recall(query, kind=kind or None, limit=limit)
        if not items:
            return ok("nothing found")
        lines = [
            f"{i.id} [{i.kind}] {time.strftime('%Y-%m-%d', time.localtime(i.updated or i.created))}"
            f"{' ' + i.about + ':' if i.about else ''} {i.body}"
            for i in items
        ]
        return ok(long_text("\n".join(lines), "recall"))

    return await authorized(action, perform)


TOOL = recall
