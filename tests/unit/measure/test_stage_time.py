"""Time regression (plan 2685-2733): a budget stage more than 20% over its limit fails.

Only the stages that run without models, network or Claude are timed here: building the
memory part of the context (0.05 s). The audio stages are timed in tests/audio on the
fixed recordings; Claude's first sentence only in the K01 kit (scripts/measure).
"""

from __future__ import annotations

import statistics
import time

from scripts.measure import budget, sources

from linux_jarvis.memory.store import open_core
from linux_jarvis.paths import Paths

OVER = 1.2  # plan: "Passar 20% do limite barra a mudança"


def test_building_the_context_stays_within_its_budget(jpaths: Paths) -> None:
    core = open_core(jpaths)
    try:
        for i in range(300):  # a well-used memory: facts, contacts and app notes
            core.remember(
                f"fato {i}: o projeto {i} fica em ~/code/p{i} e usa python", kind="fact", about=None, source="user"
            )
        for i in range(30):
            core.remember(
                f"no app {i} o botão salvar fica no canto", kind="app", about=f"org.app{i}.App", source="user"
            )
        requests = [text for text, _ in sources.REQUESTS]
        core.context(requests[0])  # warm the index once, as a running daemon has
        times = []
        for text in requests:
            t0 = time.perf_counter()
            core.context(text)
            times.append(time.perf_counter() - t0)
    finally:
        core.close()
    limit = budget.BUDGET["context"].target
    assert limit is not None
    took = statistics.median(times)
    assert took <= limit * OVER, f"context took {took:.3f} s, budget {limit} s (+20%)"
