"""Ask-channel wrappers used by the memory tools (remember).

- ``RecordingAsk`` passes questions through and remembers whether the user said yes,
  so a tool knows policy already asked (no second question for the same thing).

Use ``swap_ask(req, channel)`` to install one for the duration of a block. A recipe's
one yes for its steps is policy's own grant (``approve_list`` and
``tools.runtime.approving``), not a wrapper here.
Owner: memory (K07).
"""

from __future__ import annotations

import contextlib
from collections.abc import Iterator

from linux_jarvis.policy.types import Answer, AskChannel, Question, RequestContext


class RecordingAsk(AskChannel):
    def __init__(self, inner: AskChannel) -> None:
        self.inner = inner
        self.asked: list[tuple[Question, Answer]] = []

    @property
    def said_yes(self) -> bool:
        return any(a.yes for _q, a in self.asked)

    async def ask(self, question: Question) -> Answer:
        answer = await self.inner.ask(question)
        self.asked.append((question, answer))
        return answer


@contextlib.contextmanager
def swap_ask(req: RequestContext, channel: AskChannel) -> Iterator[AskChannel]:
    previous = req.ask
    req.ask = channel
    try:
        yield channel
    finally:
        req.ask = previous
