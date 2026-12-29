"""Tool ``remember``: save or correct a memory item (plan 1771-1772, 856-953).

Category: read; a new rule (kind="rule") is sensitive: it needs the user's yes, and
then goes to rules.md, which enters every request (R3, plan 968 and 994-995: "cria uma
regra" writes the file after the yes). One question only: policy's when it asked,
otherwise the rules file's own question.
Text from sites, e-mails and meetings never becomes a rule (plan 948-949): when the
request has read someone else's text, saving anything that later steers Claude (a
correction, profile item or app note: they come back in later requests with the
external-text mark off) needs the user's yes, asked here unless policy already asked.
Plain facts do not.

Both secret filters (ours and the vault's) run before anything else: a refused text
never reaches policy, so it is never logged nor posted as a step. The action line
holds only the kind; the text appears only in the question's fields.
Owner: memory (K07).
"""

from typing import Literal

from linux_jarvis.i18n import t
from linux_jarvis.integrations.mcp import rules as user_rules
from linux_jarvis.memory import text as memory_text
from linux_jarvis.memory.asking import RecordingAsk, swap_ask
from linux_jarvis.memory.store import calling, check_secrets
from linux_jarvis.policy.types import Action, Answer, AskChannel, Category, Question
from linux_jarvis.tools.result import ToolResult, fail, from_error, ok
from linux_jarvis.tools.runtime import authorized, host, require_request, tool

MAX_TEXT = 1500
#: Kinds that come back as instructions in later requests (profile always, app notes
#: while the app is open, corrections when the subject matches). Rules ask anyway.
STEERING = frozenset({"correction", "profile", "app"})
_WHAT = {
    "fact": "a fact",
    "profile": "a profile item",
    "correction": "a correction",
    "app": "an app note",
    "rule": "a rule",
}


class _AlreadyYes(AskChannel):
    """The user already said yes to this rule in policy's question."""

    async def ask(self, question: Question) -> Answer:
        return Answer("yes")


@tool
async def remember(
    text: str,
    kind: Literal["fact", "profile", "correction", "app", "rule"] = "fact",
    about: str = "",
) -> ToolResult:
    """Save what matters later: a fact, the user's profile, a correction, an app or
    site note, or a rule (asks the user). about: who or what it is about. Never
    passwords, codes, card or ID numbers."""
    if not text.strip():
        return fail("text is empty", "Pass one short sentence to remember.")
    if len(text) > MAX_TEXT:
        return fail(f"text is over {MAX_TEXT} characters", "Save one short sentence per item.")
    req = require_request()
    backends = host().backends
    for part in (text, about):
        if part:
            check_secrets(part, backends.secrets.redact)  # raises the refusal, before any log
    memory = backends.memory
    category = Category.SENSITIVE if kind == "rule" else Category.READ
    fields = {"Text": text, "Kind": kind} | ({"About": about} if about else {})
    action = Action("remember", category, f"remember {_WHAT.get(kind, kind)}", fields=fields)
    recorder = RecordingAsk(req.ask)

    async def perform() -> ToolResult:
        if kind == "rule":
            # shortcut: every voice rule goes to rules.md (stricter everywhere); evolve to
            # rules/<app>.md when the request names one app or site.
            ask = _AlreadyYes() if recorder.said_yes else recorder.inner
            if not await user_rules.create_rule(host().paths, text, ask):
                return from_error(memory_text.error("rule_not_saved"))
            return ok(f"saved the rule in rules.md, it applies from the next request: {' '.join(text.split())}")
        if kind in STEERING and req.external_text and not recorder.said_yes:
            answer = await recorder.inner.ask(Question(t("memory.ask_rule"), {"Text": text, "Kind": kind}))
            if not answer.yes:
                return from_error(memory_text.error("rule_needs_yes"))
        with calling(req):
            item = await memory.remember(text, kind=kind, about=about or None, source=req.origin.value)
        verb = "updated" if item.updated > item.created else "saved"
        return ok(f"{verb} {item.id} ({item.kind}): {item.body}")

    with swap_ask(req, recorder):
        return await authorized(action, perform)


TOOL = remember
