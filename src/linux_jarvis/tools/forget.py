"""Tool ``forget``: remove one memory item (plan 1777). Category: edit. Owner: memory (K07).

Forgetting deletes the item from its file, the index and the copies (M1, plan 864):
the change log, the journal and the logged request and action texts. So it carries
no undo payload (that would be one more copy) and its log line holds only the id.
"""

from linux_jarvis.memory.store import calling
from linux_jarvis.policy.types import Action, Category
from linux_jarvis.tools.result import ToolResult, fail, ok
from linux_jarvis.tools.runtime import Done, authorized, host, require_request, tool


@tool
async def forget(id: str) -> ToolResult:
    """Forget one memory item by id (from recall)."""
    memory = host().backends.memory
    item = await memory.get(id)
    if item is None:
        return fail(f"no memory item {id}", "Use recall to find the id.")
    action = Action("forget", Category.EDIT, f"forget memory item {id}", fields={"Item": item.body})

    req = require_request()

    async def perform() -> Done:
        with calling(req):
            removed = await memory.forget(id)
        if removed is None:
            return Done(fail(f"no memory item {id}", "Use recall to find the id."))
        return Done(ok(f"forgot {id}, with every copy"), summary=f"forgot memory item {id}")

    return await authorized(action, perform)


TOOL = forget
