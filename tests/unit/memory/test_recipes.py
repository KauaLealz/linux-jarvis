from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterator
from typing import Any

import pytest

from linux_jarvis import errors, tools
from linux_jarvis.core.events import EventBus
from linux_jarvis.memory.api import Recipe
from linux_jarvis.memory.events import RecipeRepeated
from linux_jarvis.memory.recipes import (
    UNKNOWN_TRIPS,
    RecipeFiles,
    RecipeService,
    exact,
    from_turn,
    task_like,
    to_toml,
    validate,
)
from linux_jarvis.memory.store import MemoryCore, MemoryService
from linux_jarvis.paths import Paths
from linux_jarvis.policy import text as _policy_text  # noqa: F401 - registers the question strings
from linux_jarvis.policy.engine import Engine
from linux_jarvis.policy.types import (
    Action,
    Answer,
    AskChannel,
    Category,
    Origin,
    Outcome,
    Question,
    RequestContext,
    Verdict,
)
from linux_jarvis.shell.api import CommandPlan
from linux_jarvis.tools import runtime
from tests import fakes
from tests.unit.policy.helpers import FakeConfirmer, write_apps

PLAN_TOML = """\
name = "prepare-workspace"
says = ["prepara meu ambiente", "set up my workspace"]
check = { windows = ["{project}", "Plane"] }
runs = 4
failures = 0

[params.project]
default = "site"

[[steps]]
terminal = { action = "open", cwd = "~/code/{project}", command = "git status" }

[[steps]]
open = { target = "~/code/{project}", app = "code" }

[[steps]]
open = { target = "https://plane.example.com/my-team" }
"""


@pytest.fixture
def files(jpaths: Paths) -> Iterator[RecipeFiles]:
    core = MemoryCore(jpaths)
    yield RecipeFiles(core.files.root / "recipes", core.conn)
    core.close()


def test_the_plan_format_reads_and_writes_back(files: RecipeFiles) -> None:
    (files.root / "prepare-workspace.toml").write_text(PLAN_TOML)
    r = files.get("prepare-workspace")
    assert r is not None and r.runs == 4 and r.params == {"project": {"default": "site"}}
    assert r.steps[0] == {"terminal": {"action": "open", "cwd": "~/code/{project}", "command": "git status"}}
    assert r.check == {"windows": ["{project}", "Plane"]}
    again = validate(__import__("tomlkit").parse(to_toml(r)), name=r.name)
    assert again == r


def test_bad_recipes_are_reported_not_fatal(files: RecipeFiles) -> None:
    (files.root / "broken.toml").write_text('name = "x"\n[[steps]]\nnope = { a = 1 }\n')
    (files.root / "prepare-workspace.toml").write_text(PLAN_TOML)
    assert [r.name for r in files.all()] == ["prepare-workspace"]
    assert "nope" in files.errors["broken.toml"]
    with pytest.raises(errors.JarvisError) as exc:
        files.get("broken")
    assert exc.value.fix


def test_runs_failures_retire_and_redo(files: RecipeFiles) -> None:
    files.save(Recipe("hello", [{"run": {"command": "echo hi"}}]))
    assert files.record_run("hello", ok=True, ms=10, trips=1).runs == 1
    assert files.record_run("hello", ok=False, ms=10, trips=1).failures == 1
    assert files.record_run("hello", ok=True, ms=10, trips=1).failures == 0  # in a row only
    files.record_run("hello", ok=False, ms=10, trips=1)
    assert files.record_run("hello", ok=False, ms=10, trips=1).retired
    redone = files.save(Recipe("hello", [{"run": {"command": "echo hi"}}]))
    assert not redone.retired and redone.runs == 2
    rows = files.conn.execute("SELECT recipe, ok FROM recipe_runs ORDER BY id").fetchall()
    assert [tuple(r) for r in rows] == [("hello", 1), ("hello", 0), ("hello", 1), ("hello", 0), ("hello", 0)]


def test_says_phrases_match_requests(files: RecipeFiles) -> None:
    (files.root / "prepare-workspace.toml").write_text(PLAN_TOML)
    for request in ("prepara meu ambiente", "Jarvis, prepara o meu ambiente", "set up my workspace please"):
        found = files.match(request)
        assert found is not None and found[0].name == "prepare-workspace", request
    for request in ("ambiente", "prepara o almoço", "abre o meu email"):
        assert files.match(request) is None, request


def test_only_the_same_words_run_a_recipe_before_claude() -> None:
    """``exact`` (core runs its recipe before the first prompt): case, accents, spaces and
    end punctuation aside; a {param} takes words and keeps their case."""
    learned = Recipe("junta", [{"run": {"command": "x"}}], says=("Junta os ERROR de /tmp/a/app.log.",))
    prep = Recipe(
        "prep", [{"open": {"target": "x"}}], says=("prepara o ambiente do {Project}",), params={"Project": {}}
    )
    old = Recipe("old", [{"open": {"target": "x"}}], says=("abre o firefox",), failures=2)
    both = [learned, prep, old]
    assert exact("junta  os error de /tmp/a/app.log", both) == (learned, {})
    assert exact("Prepara o ambiente do Site Ação!", both) == (prep, {"Project": "Site Ação"})
    assert exact("junta os ERROR de /tmp/b/app.log.", both) is None  # other values: Claude decides
    assert exact("junta os error", both) is None
    assert exact("abre o firefox", both) is None  # out of use
    assert exact("prepara o ambiente do", both) is None  # the param would stay empty


@pytest.mark.parametrize(
    ("request_", "names_a_task"),
    [
        ("continua", False),
        ("ok, continua o loop", False),
        ("de novo", False),
        ("faz de novo", False),
        ("sim, pode", False),
        ("keep going", False),
        ("again please", False),
        ("termina o que você estava fazendo", False),
        ("ambiente", False),  # too short to tell one task from another
        ("pode abrir o firefox?", True),
        ("Jarvis, prepara o meu ambiente", True),
        ("Junta as linhas com ERROR do arquivo /tmp/t18/app.log no arquivo /tmp/t18/erros.txt.", True),
    ],
)
def test_only_a_request_that_names_a_task_is_task_like(request_: str, names_a_task: bool) -> None:
    assert task_like(request_) is names_a_task


def test_a_follow_up_never_finds_or_runs_a_recipe(files: RecipeFiles) -> None:
    """Acceptance 3, task 17: "continua" was learned with the write loop as its step; a
    later bare "continua" would run it before Claude. Old files like it find nothing."""
    (files.root / "continua.toml").write_text(
        'name = "continua"\nsays = ["continua"]\n[[steps]]\n'
        'run = { command = "for i in 1 2; do :; done", changes = true }\n'
    )
    (loaded,) = files.all()
    assert loaded.says == ()
    legacy = Recipe("continua", [{"run": {"command": "x", "changes": True}}], says=("continua",))
    assert exact("continua", [legacy]) is None
    assert files.match("continua") is None and files.match("cria os arquivos e continua o loop") is None
    assert from_turn("continua", [("run", {"command": "x", "changes": True}, True)]) is None
    saved = files.save(Recipe("escrever-lista", [{"run": {"command": "x", "changes": True}}]), says=["continua"])
    assert saved.says == ()


def test_shared_folder_names_are_no_match(files: RecipeFiles) -> None:
    """Acceptance 3, task 18: task 12's recipe matched task 18's request through the path."""
    t12 = "Abre o documento /home/u/jarvis-provas/t12/carta.fodt, troca 'Prezado' por 'Caro' e salva em PDF."
    learned = from_turn(t12, [("open", {"target": "/home/u/jarvis-provas/t12/carta.fodt"}, True)])
    assert learned is not None and "home" not in learned.name and "provas" not in learned.name
    files.save(learned)
    t18 = "Junta as linhas com ERROR do arquivo /home/u/jarvis-provas/t18/app.log em /home/u/jarvis-provas/t18/e.txt"
    assert files.match(t18) is None
    assert files.match(t12.replace("Abre", "abre")) is not None


def test_secrets_never_reach_a_recipe(files: RecipeFiles) -> None:
    with pytest.raises(errors.JarvisError):
        files.save(Recipe("login", [{"act": {"steps": [{"fill": 3, "text": "senha: hunter22"}]}}]))


# --------------------------------------------------------------------------- the tool


class CountingAsk(AskChannel):
    def __init__(self, answer: str = "yes") -> None:
        self.questions: list[Question] = []
        self.answer = answer

    async def ask(self, question: Question) -> Answer:
        self.questions.append(question)
        return Answer(self.answer)


class SpyEngine(Engine):
    """The real policy engine; ``record`` keeps (tool, decided_by) instead of logging."""

    def __init__(self, paths: Paths) -> None:
        super().__init__(paths, bus=EventBus(asyncio.get_running_loop()), confirmer=FakeConfirmer())
        self.decided: list[tuple[str, str]] = []

    async def record(self, action: Action, verdict: Verdict, outcome: Outcome | None, ctx: RequestContext) -> None:
        self.decided.append((action.tool, verdict.decided_by))


@pytest.fixture
async def host(jpaths: Paths) -> AsyncIterator[fakes.Host]:
    fakes.calls.clear()
    backends = fakes.fake_backends()
    memory = MemoryService(jpaths)
    await memory.open()
    backends.register("memory", memory)
    backends.register("recipes", RecipeService(memory))
    bus = EventBus(asyncio.get_running_loop())
    h = fakes.Host(paths=jpaths, backends=backends, bus=bus)
    # Careful: edits ask, so the list question shows. The fake desktop opens Firefox on Gmail.
    write_apps(jpaths, 'mode = "careful"\n[apps]\nfirefox = "allowed"\n[sites]\n"mail.google.com" = "allowed"\n')
    engine = SpyEngine(jpaths)
    engine.load()
    h.policy = engine  # type: ignore[assignment]
    h.request = RequestContext(origin=Origin.VOICE, turn_id=7, ask=CountingAsk())
    runtime.install(h)
    yield h
    runtime.install(None)
    await memory.close()


def _decided(h: fakes.Host, tool: str) -> list[str]:
    assert isinstance(h.policy, SpyEngine)
    return [by for t, by in h.policy.decided if t == tool]


def _send_on_post(h: fakes.Host, monkeypatch: pytest.MonkeyPatch) -> None:
    """``post ...`` classifies as send/change, ``sudo ...`` as user-only."""
    shell = h.backends.shell
    original = shell.classify

    def classify(command: str, *, changes: bool, cwd: str | None) -> CommandPlan:
        if command.startswith("post"):
            return CommandPlan(command, Category.SEND_CHANGE, sandboxed=False)
        if command.startswith("sudo"):
            return CommandPlan(command, Category.USER_ONLY, sandboxed=False)
        return original(command, changes=changes, cwd=cwd)

    monkeypatch.setattr(shell, "classify", classify)


async def _save(name: str, steps: list[dict[str, Any]], check: dict[str, Any] | None = None) -> None:
    store = runtime.host().backends.recipes
    await store.save(Recipe(name, steps, check=check or {}))


async def test_one_yes_covers_every_step_shown_together(host: fakes.Host) -> None:
    steps = [{"run": {"command": "touch a", "changes": True}}, {"run": {"command": "touch b", "changes": True}}]
    await _save("two-edits", steps)
    result = await tools.call("recipe", {"action": "run", "name": "two-edits"})
    assert result.ok, result
    ask = host.request.ask  # type: ignore[union-attr]
    assert isinstance(ask, CountingAsk)
    (question,) = ask.questions  # one question for the whole recipe, from policy
    assert question.title == "Run the routine “two-edits”?"
    assert question.fields["1."].startswith("run command=touch a")
    assert question.fields["2."].startswith("run command=touch b")
    assert _decided(host, "run") == ["user:list", "user:list"]  # policy's grant, not a wrapper
    assert [c for c in fakes.calls if c[0] == "shell.run"] == [("shell.run", "touch a"), ("shell.run", "touch b")]


async def test_after_outside_text_sending_asks_again(host: fakes.Host, monkeypatch: pytest.MonkeyPatch) -> None:
    _send_on_post(host, monkeypatch)
    await _save("edit-and-post", [{"run": {"command": "touch a", "changes": True}}, {"run": {"command": "post it"}}])
    assert host.request is not None
    host.request.external_text = True
    assert (await tools.call("recipe", {"action": "run", "name": "edit-and-post"})).ok
    titles = [q.title for q in host.request.ask.questions]  # type: ignore[attr-defined]
    assert len(titles) == 2 and titles[0].startswith("Run the routine")  # the list, then the send again
    assert _decided(host, "run") == ["user:list", "user"]


async def test_a_no_to_the_list_runs_nothing(host: fakes.Host) -> None:
    await _save("two-edits", [{"run": {"command": "touch a", "changes": True}}])
    host.request.ask = CountingAsk("no")  # type: ignore[union-attr]
    result = await tools.call("recipe", {"action": "run", "name": "two-edits"})
    assert not result.ok and result.next == runtime.NEXT_REFUSED
    assert not [c for c in fakes.calls if c[0] == "shell.run"]
    r = await host.backends.recipes.get("two-edits")
    assert r is not None and r.failures == 0


async def test_a_recipe_that_only_opens_and_reads_asks_nothing(host: fakes.Host) -> None:
    await _save("look", [{"open": {"target": "site-x"}}, {"run": {"command": "echo hi"}}])
    assert (await tools.call("recipe", {"action": "run", "name": "look"})).ok
    assert host.request.ask.questions == []  # type: ignore[union-attr]


async def test_a_user_only_step_stops_the_recipe_before_anything(
    host: fakes.Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    _send_on_post(host, monkeypatch)
    await _save("root", [{"run": {"command": "touch a", "changes": True}}, {"run": {"command": "sudo reboot"}}])
    result = await tools.call("recipe", {"action": "run", "name": "root"})
    assert not result.ok and "only the user" in result.reason and result.next == runtime.NEXT_REFUSED
    assert host.request.ask.questions == [] and not fakes.calls  # type: ignore[union-attr]


async def test_check_proves_it_worked(host: fakes.Host, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("linux_jarvis.tools.recipe.CHECK_WAIT", 0.0)

    async def window(ref: str | None) -> Any:
        if ref and "Plane" in ref:
            raise errors.JarvisError("no window", "open it")
        return fakes.WIN

    monkeypatch.setattr(host.backends.desktop, "window", window)
    await _save("ws", [{"open": {"target": "{project}"}}], check={"windows": ["{project}", "Plane"]})
    first = await tools.call("recipe", {"action": "run", "name": "ws", "params": {"project": "site"}})
    assert not first.ok and "window 'Plane' is not open" in first.reason
    second = await tools.call("recipe", {"action": "run", "name": "ws", "params": {"project": "site"}})
    assert "out of use" in second.reason
    third = await tools.call("recipe", {"action": "run", "name": "ws"})
    assert not third.ok and "failed twice in a row" in third.reason


async def test_third_run_offers_to_schedule(host: fakes.Host) -> None:
    seen: list[RecipeRepeated] = []
    host.bus.subscribe(RecipeRepeated, seen.append)
    await _save("hello", [{"run": {"command": "echo hi"}}])
    texts = [(await tools.call("recipe", {"action": "run", "name": "hello"})).text for _ in range(3)]
    assert "schedule" not in texts[1] and "schedule" in texts[2]
    await host.bus.drain()
    assert [e.runs for e in seen] == [3]


async def test_saving_takes_placeholders_as_params(host: fakes.Host) -> None:
    result = await tools.call(
        "recipe",
        {
            "action": "save",
            "name": "Mandar Relatório",
            "steps": [{"open": {"target": "~/reports/{day}.pdf"}}],
            "params": {"day": "today"},
        },
    )
    assert result.ok and "mandar-relatorio" in result.text
    saved = await host.backends.recipes.get("mandar-relatorio")
    assert saved is not None and saved.params == {"day": {"default": "today"}}
    nested = await tools.call("recipe", {"action": "save", "name": "x", "steps": [{"recipe": {"name": "y"}}]})
    assert not nested.ok


async def test_the_list_yes_never_answers_another_question(host: fakes.Host, monkeypatch: pytest.MonkeyPatch) -> None:
    """The user saw the steps; a microphone question asked inside a step was never
    shown, so it still reaches the user."""
    seen: list[str] = []
    original = host.backends.desktop.open

    async def open_asking(target: Any, *, cancel: Any) -> Any:
        req = runtime.request()
        assert req is not None
        seen.append((await req.ask.ask(Question("Record your own voice too?"))).value)
        return await original(target, cancel=cancel)

    monkeypatch.setattr(host.backends.desktop, "open", open_asking)
    host.request.ask = CountingAsk("no")  # type: ignore[union-attr]
    ask = host.request.ask  # type: ignore[union-attr]
    ask.answer = "yes"  # type: ignore[attr-defined]
    await _save("mix", [{"run": {"command": "touch a", "changes": True}}, {"open": {"target": "site-x"}}])
    assert (await tools.call("recipe", {"action": "run", "name": "mix"})).ok
    titles = [q.title for q in ask.questions]  # type: ignore[attr-defined]
    assert titles == ["Run the routine “mix”?", "Record your own voice too?"]
    assert seen == ["yes"]  # answered by the user


class Answers(AskChannel):
    def __init__(self, *values: str) -> None:
        self.values = list(values)

    async def ask(self, question: Question) -> Answer:
        return Answer(self.values.pop(0) if self.values else "no")


async def test_a_refused_step_is_not_a_recipe_failure(host: fakes.Host, monkeypatch: pytest.MonkeyPatch) -> None:
    _send_on_post(host, monkeypatch)
    await _save("post", [{"run": {"command": "post it"}}])
    assert host.request is not None
    host.request.external_text = True  # sending asks again
    for _ in range(3):
        host.request.ask = Answers("yes", "no")  # yes to the list, no to the send
        result = await tools.call("recipe", {"action": "run", "name": "post"})
        assert not result.ok and result.next == runtime.NEXT_REFUSED
    r = await host.backends.recipes.get("post")
    assert r is not None and r.failures == 0 and not r.retired
    memory = host.backends.memory
    count = await memory.run(lambda: memory.core.conn.execute("SELECT count(*) FROM recipe_runs").fetchone()[0])  # type: ignore[attr-defined]
    assert count == 0


async def test_runs_get_the_turns_trips_when_it_ends(jpaths: Paths) -> None:
    memory = MemoryService(jpaths)
    await memory.open()
    try:
        store = RecipeService(memory, turn_id=lambda: 7)
        await store.save(Recipe("hello", [{"run": {"command": "echo hi"}}]))
        await store.record_run("hello", ok=True, ms=5, trips=UNKNOWN_TRIPS)

        async def trips() -> list[Any]:
            rows = await memory.run(lambda: store.files.conn.execute("SELECT trips FROM recipe_runs").fetchall())
            return [r[0] for r in rows]

        assert await trips() == [None]  # not known yet, never a made-up number
        await store.fill_trips(7, 2)
        assert await trips() == [2]
    finally:
        await memory.close()
