"""Tool ``listen``: transcribe an app's sound (plan 1768-1769, 726-805, 2220-2249).

Category: sensitive to start (always asks); free to read and stop. Owner: capture (K20/K21).
"""

from typing import Literal

from linux_jarvis.audio.api import ListenState
from linux_jarvis.audio.capture import texts  # noqa: F401 - registers the strings
from linux_jarvis.audio.capture.meet import is_chrome
from linux_jarvis.i18n import t
from linux_jarvis.policy.types import Action, Category
from linux_jarvis.tools.result import ToolResult, fail, ok
from linux_jarvis.tools.runtime import authorized, host, long_text, tool


def _render(state: ListenState) -> str:
    head = f"listening to {state.app}" if state.active else "not listening"
    lines = [head] + ([f"note: {state.note}"] if state.note else [])
    lines += [f"{line.speaker or '(no name)'}: {line.text}" for line in state.lines]
    return long_text("\n".join(lines), "listen")


@tool
async def listen(action: Literal["start", "stop", "read"] = "read", app: str = "") -> ToolResult:
    """Transcribe an app's sound (a call, a video). start (default: the app playing
    now); read: state and latest lines; stop. Never guess unnamed speakers."""
    capture = host().backends.capture
    if action == "start":
        target = await capture.resolve_app(app or None)
        if target is None:
            return fail("no app is playing sound", "Ask the user which app to listen to.")
        fields = {t("capture.field.app"): target}
        if is_chrome(target):  # warn before starting (plan 2244-2245)
            fields[t("capture.field.note")] = t("capture.chrome")
        act = Action("listen", Category.SENSITIVE, f"listen to {target}", app=target, fields=fields)

        async def start() -> ToolResult:
            return ok(_render(await capture.start(target)))

        return await authorized(act, start)

    act = Action("listen", Category.READ, f"listen {action}", app=app or None)

    async def other() -> ToolResult:
        # read returns enough of the transcript to answer questions during a meeting (O7);
        # long text goes to a file whose path Claude gets.
        state = await (capture.stop(app or None) if action == "stop" else capture.read(app or None, last=400))
        return ok(_render(state))

    return await authorized(act, other)


TOOL = listen
