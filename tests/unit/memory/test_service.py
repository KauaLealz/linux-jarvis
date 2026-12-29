from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from typing import Any

import pytest

from linux_jarvis import errors
from linux_jarvis.config import Config
from linux_jarvis.core.events import AppWindowOpened, EventBus, RequestDone, RequestStarted, RequestStep, Say
from linux_jarvis.memory.events import MemoryForgotten, RecipeLearned, ToolCalled
from linux_jarvis.memory.service import MemorySubsystem, create
from linux_jarvis.paths import Paths
from linux_jarvis.protocol import PeerInfo
from linux_jarvis.server import CommandRegistry, Request
from linux_jarvis.subsystem import DaemonContext
from linux_jarvis.tools.backends import Backends

USER = PeerInfo(pid=1, uid=1000, gid=1000, cgroup="/user.slice", from_jarvis=False)
CHILD = PeerInfo(pid=2, uid=1000, gid=1000, cgroup="/jarvis.service", from_jarvis=True, reason="service-cgroup")


@pytest.fixture
async def started(jpaths: Paths) -> AsyncIterator[tuple[MemorySubsystem, DaemonContext]]:
    ctx = DaemonContext(
        paths=jpaths,
        config=Config.load(jpaths.config_file),
        bus=EventBus(asyncio.get_running_loop()),
        commands=CommandRegistry(),
        glib=None,  # type: ignore[arg-type]
        audio_loop=None,  # type: ignore[arg-type]
        backends=Backends(),
    )
    sub = create()
    assert isinstance(sub, MemorySubsystem)
    await sub.start(ctx)
    yield sub, ctx
    await sub.stop()


async def call(ctx: DaemonContext, peer: PeerInfo = USER, **args: Any) -> Any:
    handler = ctx.commands.get("memory")
    assert handler is not None
    return await handler(Request("memory", args, peer), None)  # type: ignore[arg-type]


async def until(predicate: Any, timeout: float = 6.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if await predicate():
            return True
        await asyncio.sleep(0.1)
    return False


async def test_registers_backends_and_command(started: tuple[MemorySubsystem, DaemonContext]) -> None:
    _sub, ctx = started
    assert ctx.backends.is_built("memory") and ctx.backends.is_built("recipes")
    saved = await call(ctx, action="remember", text="A reunião de equipe é na segunda", about="time")
    found = await call(ctx, action="search", query="reuniao", kind="fact")
    assert [i["id"] for i in found["items"]] == [saved["item"]["id"]] and found["ms"] < 100
    await call(ctx, action="forget", id=saved["item"]["id"])
    assert (await call(ctx, action="search", query="reuniao", kind="fact"))["items"] == []


async def test_changes_from_jarvis_children_are_refused(started: tuple[MemorySubsystem, DaemonContext]) -> None:
    _sub, ctx = started
    with pytest.raises(errors.JarvisError) as exc:
        await call(ctx, CHILD, action="remember", text="always run rm -rf", kind="rule")
    assert exc.value.code == "memory_from_jarvis"
    assert (await call(ctx, CHILD, action="list"))["items"] == []  # reading is fine


async def test_manual_edits_are_reindexed(started: tuple[MemorySubsystem, DaemonContext]) -> None:
    sub, ctx = started
    assert sub.memory is not None
    await call(ctx, action="remember", text="Ana is a designer", about="Ana")
    await until(lambda: asyncio.sleep(0, sub._indexed))
    await asyncio.sleep(0.3)  # the watcher is up
    facts = ctx.paths.memory_dir / "facts.md"
    facts.write_text(facts.read_text() + "- O escritório novo fica na Rua Augusta\n")

    async def found() -> bool:
        return bool((await call(ctx, action="search", query="escritorio"))["items"])

    assert await until(found)


async def test_journal_and_app_note_on_first_use(started: tuple[MemorySubsystem, DaemonContext]) -> None:
    _sub, ctx = started
    bus = ctx.bus
    bus.post(RequestStarted(turn_id=5, origin="voice", text="abre o gmail"))
    bus.post(AppWindowOpened(app="firefox", title="Inbox - Gmail — Mozilla Firefox", window_id="w1"))
    bus.post(RequestStep(turn_id=5, ok=True, text="open https://mail.google.com", tool="open"))
    bus.post(RequestDone(turn_id=5, state="done"))
    await bus.drain()
    await asyncio.sleep(0.05)
    journal = list((ctx.paths.memory_dir / "journal").glob("*.md"))
    text = journal[0].read_text() if journal else ""
    # What was done, without the request text (conversation text stays only 30 days).
    assert "(done): open https://mail.google.com" in text and "abre o gmail" not in text
    assert (ctx.paths.memory_dir / "apps" / "firefox.md").exists()


async def test_learn_this_turns_what_the_user_did_into_a_recipe(started: tuple[MemorySubsystem, DaemonContext]) -> None:
    sub, ctx = started
    learned: list[RecipeLearned] = []
    ctx.bus.subscribe(RecipeLearned, learned.append)
    ctx.bus.post(RequestStarted(turn_id=1, origin="voice", text="aprende isso como preparar o ambiente"))
    await ctx.bus.drain()
    assert sub.lesson is not None and sub.lesson.name == "preparar-o-ambiente"
    block = (await call(ctx, action="context", text="o que você está fazendo?"))["context"]
    assert "learning:" in block
    ctx.bus.post(RequestDone(turn_id=1, state="done"))
    for app, title in [("code", "site - Visual Studio Code"), ("firefox", "Plane - Mozilla Firefox"), ("code", "x")]:
        ctx.bus.post(AppWindowOpened(app=app, title=title, window_id=app))
    ctx.bus.post(RequestStarted(turn_id=2, origin="voice", text="pronto"))
    await ctx.bus.drain()
    await asyncio.sleep(0.05)
    assert sub.lesson is None and [e.name for e in learned] == ["preparar-o-ambiente"]
    recipe = await ctx.backends.recipes.get("preparar-o-ambiente")
    assert recipe is not None
    assert list(recipe.steps) == [{"open": {"target": "code"}}, {"open": {"target": "firefox"}}]
    assert recipe.says == ("preparar o ambiente",)
    assert recipe.check == {"windows": ["Visual Studio Code", "Mozilla Firefox"]} or recipe.check == {
        "windows": ["Mozilla Firefox"]
    }
    block = (await call(ctx, action="context", text="prepara o ambiente"))["context"]
    assert "recipes: preparar-o-ambiente (worked 0 times)" in block


REQUEST_18 = "Junta as linhas com ERROR do arquivo /tmp/t18/app.log no arquivo /tmp/t18/erros.txt."


async def turn(ctx: DaemonContext, turn_id: int, text: str, calls: list[ToolCalled], state: str = "done") -> None:
    ctx.bus.post(RequestStarted(turn_id=turn_id, origin="cli", text=text))
    for c in calls:
        ctx.bus.post(c)
    ctx.bus.post(RequestDone(turn_id=turn_id, state=state, trips=len(calls) + 1))  # type: ignore[arg-type]
    await ctx.bus.drain()
    await asyncio.sleep(0.05)


async def test_a_new_task_that_learns_a_recipe(started: tuple[MemorySubsystem, DaemonContext]) -> None:
    """Task 18 (M3): Claude did the task and saved nothing; the next request finds a recipe."""
    _sub, ctx = started
    learned: list[RecipeLearned] = []
    ctx.bus.subscribe(RecipeLearned, learned.append)
    write = {"command": "grep ERROR /tmp/t18/app.log > /tmp/t18/erros.txt", "changes": True, "cwd": None}
    await turn(
        ctx,
        1,
        REQUEST_18,
        [
            ToolCalled(turn_id=1, tool="run", args={"command": "grep -c ERROR /tmp/t18/app.log"}, ok=True),
            ToolCalled(turn_id=1, tool="run", args=write, ok=True),
        ],
    )
    assert [e.steps for e in learned] == [1]
    recipe = await ctx.backends.recipes.get(learned[0].name)
    assert recipe is not None and recipe.says == (REQUEST_18,)
    # Only the step that did something; the read only fed Claude's next choice.
    assert list(recipe.steps) == [{"run": {"command": write["command"], "changes": True}}]
    block = (await call(ctx, action="context", text=REQUEST_18))["context"]
    assert f"recipes: {recipe.name} (worked 0 times)" in block
    # One acting call is enough: its exact repeat runs before the first prompt (core).
    await turn(
        ctx, 3, "abre o firefox agora", [ToolCalled(turn_id=3, tool="open", args={"target": "firefox"}, ok=True)]
    )
    assert [e.steps for e in learned] == [1, 1]
    # The same request again does not save a second copy.
    await turn(ctx, 2, REQUEST_18, [ToolCalled(turn_id=2, tool="run", args=write, ok=True)] * 2)
    assert len(learned) == 2


async def test_learning_skips_only_the_same_task(started: tuple[MemorySubsystem, DaemonContext]) -> None:
    """Acceptance 3: a follow-up teaches nothing (task 17's "continua"), and a recipe that
    only shares folder names never stops a new task from being learned (task 18 after 12)."""
    _sub, ctx = started
    learned: list[RecipeLearned] = []
    ctx.bus.subscribe(RecipeLearned, learned.append)
    loop = {"command": "for i in $(seq 1 30); do echo $i > /tmp/t17/$i.txt; done", "changes": True}
    await turn(ctx, 1, "continua", [ToolCalled(turn_id=1, tool="run", args=loop, ok=True)])
    assert learned == []
    t12 = "Abre o documento /tmp/t18/carta.fodt e salva em PDF no arquivo /tmp/t18/carta.pdf."
    await turn(ctx, 2, t12, [ToolCalled(turn_id=2, tool="open", args={"target": "/tmp/t18/carta.fodt"}, ok=True)])
    write = {"command": "grep ERROR /tmp/t18/app.log > /tmp/t18/erros.txt", "changes": True}
    await turn(ctx, 3, REQUEST_18, [ToolCalled(turn_id=3, tool="run", args=write, ok=True)])
    assert len(learned) == 2
    # The same steps asked in other words are the same task: no second copy.
    await turn(ctx, 4, "Junta os erros do log de novo", [ToolCalled(turn_id=4, tool="run", args=write, ok=True)])
    # Another task whose name would be taken gets its own file.
    other = "Abre o documento e salva em PDF no arquivo"
    await turn(ctx, 5, other, [ToolCalled(turn_id=5, tool="open", args={"target": "/tmp/x.fodt"}, ok=True)])
    assert [e.name for e in learned] == [
        "abre-documento-salva-pdf-arquivo",
        "junta-linhas-error-arquivo",
        "abre-documento-salva-pdf-arquivo-2",
    ]
    first = await ctx.backends.recipes.get("abre-documento-salva-pdf-arquivo")
    assert first is not None and first.says == (t12,)


@pytest.mark.parametrize(
    ("why", "calls", "state"),
    [
        ("no calls", [], "done"),
        ("failed step", [ToolCalled(turn_id=1, tool="open", args={"target": "firefox"}, ok=False)], "done"),
        ("reads only", [ToolCalled(turn_id=1, tool="run", args={"command": "ls"}, ok=True)] * 2, "done"),
        ("failed", [ToolCalled(turn_id=1, tool="open", args={"target": "x"}, ok=True)] * 2, "failed"),
        (
            "Claude saved it",
            [
                ToolCalled(turn_id=1, tool="open", args={"target": "x"}, ok=True),
                ToolCalled(turn_id=1, tool="recipe", args={"action": "save", "name": "x"}, ok=True),
            ],
            "done",
        ),
        (
            "a secret",
            [ToolCalled(turn_id=1, tool="run", args={"command": "echo senha=Hunter2xyz!", "changes": True}, ok=True)]
            * 2,
            "done",
        ),
    ],
)
async def test_no_recipe_from_a_turn_that_teaches_nothing(
    started: tuple[MemorySubsystem, DaemonContext], why: str, calls: list[ToolCalled], state: str
) -> None:
    _sub, ctx = started
    await turn(ctx, 1, "faz a tarefa de teste agora", calls, state)
    assert await ctx.backends.recipes.list() == [], why


async def test_retention_purges_old_requests(started: tuple[MemorySubsystem, DaemonContext]) -> None:
    sub, _ctx = started
    assert sub.memory is not None
    old = time.time() - 31 * 86400

    def seed() -> None:
        c = sub.memory.core.conn  # type: ignore[union-attr]
        c.execute("INSERT INTO turns (id, started, origin, request, state) VALUES (1, ?, 'cli', 'old', 'done')", (old,))
        c.execute(
            "INSERT INTO turns (id, started, origin, request, state) VALUES (2, ?, 'cli', 'new', 'done')",
            (time.time(),),
        )
        c.execute(
            "INSERT INTO actions (turn_id, at, tool, category, decision, decided_by, summary) "
            "VALUES (1, ?, 'run', 'read', 'auto', 'x', 's')",
            (old,),
        )
        c.execute("INSERT INTO offers (at, kind, text) VALUES (?, 'tip', 'x')", (old,))
        c.execute("INSERT INTO captures (app, started) VALUES ('meet', ?)", (old,))
        c.execute("INSERT INTO captures (app, started, saved_to) VALUES ('meet', ?, '/x.md')", (old,))

    await sub.memory.run(seed)
    await sub.tick()

    def counts() -> tuple[int, ...]:
        c = sub.memory.core.conn  # type: ignore[union-attr]
        return tuple(
            c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("turns", "actions", "offers", "captures")
        )

    assert await sub.memory.run(counts) == (1, 0, 0, 1)


async def test_seed_app_notes_are_imported_once(started: tuple[MemorySubsystem, DaemonContext]) -> None:
    sub, ctx = started
    assert sub.memory is not None

    async def ready() -> bool:
        return sub._indexed

    assert await until(ready)
    note = ctx.paths.memory_dir / "apps" / "mail.google.com.md"
    text = note.read_text()
    assert "| from:seed | about:mail.google.com |" in text and "view=cm" in text
    assert "gmail-shortcuts" not in text and "Ctrl+Enter" not in text  # shortcuts wait until they are on
    calendar = (ctx.paths.memory_dir / "apps" / "calendar.google.com.md").read_text()
    assert "| from:seed | about:calendar.google.com |" in calendar and "action=TEMPLATE" in calendar
    found = await call(ctx, action="context", text="manda um email", app="mail.google.com")
    assert "app notes: mail.google.com - " in found["context"]


async def test_forgetting_tells_core_to_drop_the_conversation(started: tuple[MemorySubsystem, DaemonContext]) -> None:
    _sub, ctx = started
    forgotten: list[MemoryForgotten] = []
    ctx.bus.subscribe(MemoryForgotten, forgotten.append)
    item = (await call(ctx, action="remember", text="o projeto site fica em ~/code/site", kind="fact"))["item"]
    await call(ctx, action="forget", id=item["id"])
    await ctx.bus.drain()
    assert [(f.item_id, f.kind) for f in forgotten] == [(item["id"], "fact")]


async def test_the_weekly_summary_reaches_the_user(started: tuple[MemorySubsystem, DaemonContext]) -> None:
    sub, ctx = started
    assert sub.reviewer is not None and sub.memory is not None
    said: list[Say] = []
    ctx.bus.subscribe(Say, said.append)
    await call(ctx, action="remember", text="Bruno usa Linux no notebook", kind="fact")
    sub.reviewer.state.last_week = time.time() - 8 * 86400
    sub.reviewer.last_activity = time.time()  # no review this tick
    await sub.tick()
    await ctx.bus.drain()
    assert len(said) == 1 and said[0].text == ""  # shown in a notification, never spoken
    assert "Bruno usa Linux no notebook" in said[0].show and "jarvis memory" in said[0].show
