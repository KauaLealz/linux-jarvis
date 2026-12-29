"""The permission engine: gathers the facts, reads the table, asks, logs (K04).

``Engine.authorize`` turns an ``Action`` and its request into ``rules.Facts``, asks
``rules.decide`` and carries the plan out: go ahead, refuse with a one-line reason,
ask a yes (60 s = no) or run the auto-mode countdown (10 s). ``record`` writes the
action log. Mode and app changes go through ``change_mode`` / ``change_app``:
tightening applies at once, loosening waits for a click on a notification and is
refused when the request comes from Jarvis itself (plan 1897-1909).

Owner: policy (K04).
"""

from __future__ import annotations

import asyncio
import contextvars
import itertools
import logging
import re
import secrets
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from linux_jarvis import errors
from linux_jarvis.core.events import AskAnswered, AskStarted, EventBus, ModeChanged, Say
from linux_jarvis.i18n import t
from linux_jarvis.integrations.browser.api import is_private_window, lookup_site
from linux_jarvis.paths import Paths
from linux_jarvis.policy import apps as appsfile
from linux_jarvis.policy import ask as asking
from linux_jarvis.policy import text as _text  # noqa: F401 - registers the strings
from linux_jarvis.policy.apps import AppsFile, Change, PolicyState, Rule
from linux_jarvis.policy.log import ActionLog, action_line, answer_text, fallback_redact, line
from linux_jarvis.policy.rules import (
    APP_RANK,
    MODE_RANK,
    SITE_RANK,
    AppState,
    Effect,
    Facts,
    Plan,
    decide,
    permission_loosens,
)
from linux_jarvis.policy.types import (
    Action,
    AppPermission,
    AskChannel,
    Category,
    Decision,
    Mode,
    Origin,
    Outcome,
    PolicyEngine,
    Question,
    RequestContext,
    Verdict,
)
from linux_jarvis.protocol import PeerInfo

log = logging.getLogger(__name__)

#: Commands still allowed with the screen locked: stop is a socket command; these are
#: the sound commands voice runs through ``run`` (plan 1915-1916), each with the
#: subcommands that only change sound or playback. The subcommand is the first word that
#: is not an option, so ``playerctl -p spotify pause`` does not count (use --player=).
SOUND_COMMANDS: dict[str, frozenset[str]] = {
    "wpctl": frozenset({"set-volume", "set-mute", "get-volume", "status"}),
    "pactl": frozenset({"set-sink-volume", "set-sink-mute", "set-source-volume", "set-source-mute"}),
    "playerctl": frozenset({"play", "pause", "play-pause", "stop", "next", "previous", "volume", "status"}),
    "amixer": frozenset({"set", "sset", "get", "sget"}),
}
#: Any of these makes the line more than one simple command (lists, pipes, substitution,
#: redirection, quoting, globbing): it no longer counts as a sound command.
SHELL_CHARS = frozenset(";&|`$<>(){}[]*?~!#'\"\\\n")
#: Files that run on their own (plan 1910-1912): changing one is sensitive.
AUTOSTART_FILES = frozenset({".bashrc", ".profile", ".bash_profile", ".zshrc", ".zprofile"})
AUTOSTART_DIRS = (".config/autostart", ".config/systemd", ".local/bin", ".claude")
OWN_ASK_IDS = 1 << 20  # ids of policy's own AskStarted events (others use small ids)
GRANT_SECONDS = 600.0
#: Set by ``jarvis undo`` while it runs the steps of an undo: the id of the action being
#: undone. Those steps are logged as part of that undo, never as something to undo next.
UNDOING: contextvars.ContextVar[int | None] = contextvars.ContextVar("jarvis_policy_undoing", default=None)


#: Verbs of an MCP write that adds something new. The end-of-meeting list covers only these.
ADDING_WORDS = frozenset({"create", "new"})
#: Verbs that change, remove or give access to what is already there (add_member): never
#: under the meeting list.
CHANGING_WORDS = frozenset(
    (  # noqa: SIM905 - a word list reads better as one string
        "update edit modify change set put patch replace upsert overwrite delete remove del rm destroy drop "
        "purge clear reset archive unarchive move rename trash close reopen merge revert restore share unshare "
        "invite grant revoke transfer assign unassign add append"
    ).split()
)


def only_adds(action: Action) -> bool:
    """The MCP tool name (and its ``action`` argument) says it creates and nothing else:
    ``create_document``, ``work_items`` with action "create"; not ``update_document``,
    ``delete_document`` or ``create_or_update``."""
    name = f"{action.details.get('mcp_tool') or ''} {action.details.get('action') or ''}"
    words = set(re.findall(r"[a-z0-9]+", re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", name).lower()))
    return bool(words & ADDING_WORDS) and not words & CHANGING_WORDS


@dataclass
class Grant:
    """One yes for a whole list (a recipe's steps, the end-of-meeting list)."""

    turn_id: int | None
    max_category: Category
    covers_external_text: bool  # only the end-of-meeting list (plan 1107-1108)
    expires: float
    #: (server, category) of each listed MCP item not used yet. A grant without a turn
    #: (the end-of-meeting list, approved before its save turn exists) covers only these.
    items: list[tuple[str, Category]] = field(default_factory=list)


@dataclass(eq=False)
class Pending:
    """A loosening shown on a notification, waiting for the click."""

    title: str
    future: asyncio.Future[bool]
    task: asyncio.Task[None] | None = None


def is_browser(app: str) -> bool:
    # shortcut: the browser api has no is_browser yet (asked in requests/policy.md); a
    # "private browsing" name marks a window private exactly when the app is a browser.
    return is_private_window(app, "private browsing")


def is_sound_command(line: str) -> bool:
    """One simple sound command (``wpctl set-volume @DEFAULT_AUDIO_SINK@ 10%-``), nothing more."""
    if any(c in SHELL_CHARS for c in line):
        return False
    words = line.split()
    if not words or words[0] not in SOUND_COMMANDS:
        return False
    sub = next((w for w in words[1:] if not w.startswith("-")), None)
    return sub in SOUND_COMMANDS[words[0]]


class Engine(PolicyEngine):
    def __init__(
        self,
        paths: Paths,
        *,
        bus: EventBus | None = None,
        confirmer: asking.Confirmer | None = None,
        clock: Callable[[], float] = time.time,
        countdown_seconds: float = asking.COUNTDOWN_SECONDS,
        ask_timeout: float = asking.ASK_TIMEOUT,
        redact: Callable[[str], str] = fallback_redact,
    ) -> None:
        self.paths = paths
        self.bus = bus
        self.confirmer = confirmer or asking.DesktopConfirmer()
        self.clock = clock
        self.countdown_seconds = countdown_seconds
        self.ask_timeout = ask_timeout
        self.redact = redact
        self.file = AppsFile(paths.apps_file, paths.state_dir / "policy" / "applied.toml")
        self.log = ActionLog(paths.db_file, clock=clock)
        self.state = PolicyState()
        # None: not known yet (the service is still asking the screen saver). Voice
        # requests count it as locked: someone else's voice must not act (plan 1115-1117).
        self.locked: bool | None = False
        self.questions = asking.OpenQuestions()
        self.pending: list[Pending] = []
        self.new_apps: dict[str, float] = {}
        # shortcut: in memory, so after a restart auto mode tells about a new app once
        # more; persist it (or the suggestion, with a click) if that turns out noisy.
        self.informed_new_apps: set[str] = set()
        self.extra_rules: dict[str, tuple[Rule, ...]] = {}  # source -> rules (integrations)
        #: Auto mode with a new app follows this suggestion (setup K05 may replace it).
        self.suggest: Callable[[str], AppPermission] = lambda app: AppPermission.ON_REQUEST
        self._grants: dict[str, Grant] = {}
        self._ask_ids = itertools.count(OWN_ASK_IDS)
        self._other_asks: dict[int, str] = {}
        self._file_pending = False
        self._file_task: asyncio.Future[None] | None = None
        self.problems: list[str] = []

    # ================================================================= state

    def load(self) -> None:
        """Read apps.toml at start. Differences from the last applied state are treated
        like an edit: tightening applies, loosening waits for a click."""
        snapshot = self.file.load_snapshot()
        incoming = self.file.read()
        if incoming is None and self.file.problems:  # not valid TOML: fail closed
            self.state = snapshot or PolicyState(mode=Mode.CAREFUL)
        elif snapshot is None:
            self.state = incoming or PolicyState()
            self.file.save_snapshot(self.state)
        else:
            self.state = snapshot
            self._absorb(incoming or PolicyState())
        self.problems = list(self.file.problems)

    def refresh(self) -> None:
        """Pick up a hand edit of apps.toml (checked before every decision)."""
        if not self.file.changed():
            return
        incoming = self.file.read()
        self.problems = list(self.file.problems)
        if incoming is None and self.file.problems:
            return  # keep the last good state; doctor and status say what is wrong
        self._absorb(incoming or PolicyState())

    def _absorb(self, incoming: PolicyState) -> None:
        changes = appsfile.diff(self.state, incoming)
        loose = [c for c in changes if c.looser]
        if not changes:
            return
        if not loose:
            self._set(incoming, tool="apps", summary=t("policy.log.file_tightened"), decided_by="file")
            return
        tight = [c for c in changes if not c.looser]
        if tight:
            self._set(
                appsfile.apply(self.state, tight),
                tool="apps",
                summary=t("policy.log.file_tightened"),
                decided_by="file",
            )
        else:
            self.file.save_snapshot(self.state)
        if self._file_pending:
            return
        self._file_pending = True
        body = "; ".join(self._describe(c) for c in loose)

        def on_click(state: PolicyState) -> PolicyState:
            return appsfile.apply(state, loose)

        def on_no() -> None:
            # Put the file back to what is in force, so it never claims more than that.
            self.file.write(self.state)

        self._file_task = asyncio.ensure_future(self._loosen_from_file(body, on_click, on_no))

    async def _loosen_from_file(
        self, body: str, on_click: Callable[[PolicyState], PolicyState], on_no: Callable[[], None]
    ) -> None:
        def done() -> None:
            self._file_pending = False

        try:
            await self._confirm(t("policy.confirm.title_file"), body, on_click, body, on_no=on_no, on_done=done)
        except errors.JarvisError:
            on_no()
            done()

    def _set(self, state: PolicyState, *, tool: str, summary: str, decided_by: str) -> None:
        old = self.state
        self.state = state
        self.file.write(state)
        if (old.mode, old.mode_until) != (state.mode, state.mode_until) and self.bus is not None:
            self.bus.post(ModeChanged(mode=state.mode.value, until=state.mode_until, previous=old.mode.value))
        row = self.log.insert(
            turn_id=None,
            tool=tool,
            app=None,
            category=Category.SEND_CHANGE,
            decision=Decision.AUTO if decided_by != "user:click" else Decision.ASKED,
            decided_by=decided_by,
            summary=summary,
            undo=None,
            ok=True,
        )
        self.log.publish(action_line(row))

    def check_deadline(self) -> None:
        """A timed mode ends: back to the mode before (plan P3)."""
        until = self.state.mode_until
        if until is None or self.clock() < until:
            return
        back = self.state.mode_before or appsfile.DEFAULT_MODE
        summary = t("policy.log.mode_back", mode=t(f"mode.{back.value}"))
        self._set(appsfile.with_mode(self.state, back, None), tool="mode", summary=summary, decided_by="deadline")

    def _describe(self, c: Change) -> str:
        if c.kind == "mode":
            return t("policy.change.mode", old=mode_label(c.old[0], c.old[1]), new=mode_label(c.new[0], c.new[1]))
        if c.kind in ("app", "site"):
            new = t(f"policy.perm.{c.new.value}") if c.new else t("policy.perm.none")
            return t("policy.change.app", target=c.key, perm=new)
        if c.kind == "login":
            return t("policy.change.login", site=c.key)
        return t("policy.change.rule", target=c.key)

    # ================================================================= PolicyQueries

    @property
    def mode(self) -> Mode:
        """The mode in force now; a timed mode past its deadline is already the one before."""
        st = self.state
        if st.mode_until is not None and self.clock() >= st.mode_until:
            return st.mode_before or appsfile.DEFAULT_MODE
        return st.mode

    @property
    def mode_until(self) -> float | None:
        until = self.state.mode_until
        return until if until is not None and self.clock() < until else None

    def app_permission(self, app: str | None, site: str | None = None) -> AppPermission | None:
        """The stricter of the app's entry and the site's (most specific ``[sites]`` key
        covering the host); None when neither has one. Reads only: no question, no
        new-app record, no log line."""
        found = [p for p in (self.state.apps.get(app) if app else None, self._site_permission(site)) if p]
        return max(found, key=lambda p: SITE_RANK[p], default=None)

    def _site_permission(self, site: str | None) -> AppPermission | None:
        hit = lookup_site(site, self.state.sites)
        return hit[1] if hit else None

    # ================================================================= loosening

    async def _confirm(
        self,
        title: str,
        body: str,
        make: Callable[[PolicyState], PolicyState],
        what: str,
        *,
        tool: str = "apps",
        on_no: Callable[[], None] | None = None,
        on_done: Callable[[], None] | None = None,
    ) -> None:
        """Show the notification (raises when it cannot), then wait for the click in the
        background. Until then the change is not in force and act is frozen."""
        fut = await self.confirmer.show(
            title, body, allow=t("policy.confirm.allow"), deny=t("policy.confirm.deny"), timeout=asking.CONFIRM_TIMEOUT
        )
        pending = Pending(title, fut)
        self.pending.append(pending)
        self.questions.opened(pending, asking.CONFIRM_TIMEOUT)

        async def wait() -> None:
            try:
                clicked = await fut
            except asyncio.CancelledError:
                clicked = False
            finally:
                self.questions.closed(pending)
                if pending in self.pending:
                    self.pending.remove(pending)
                if on_done is not None:
                    on_done()
            if clicked:
                self._set(make(self.state), tool=tool, summary=what, decided_by="user:click")
                return
            if on_no is not None:
                on_no()
            self._log_refused(tool, t("policy.log.not_confirmed", what=what), "user:click")

        pending.task = asyncio.ensure_future(wait())

    async def change_mode(
        self, mode: Mode, *, seconds: float | None = None, peer: PeerInfo | None = None
    ) -> dict[str, Any]:
        """``jarvis mode``: tighten now, or show the notification to loosen."""
        self.refresh()
        self.check_deadline()
        until = self.clock() + seconds if seconds else None
        name = t(f"mode.{mode.value}")
        label = mode_label(mode, until)
        old = mode_label(self.state.mode, self.state.mode_until)
        if not appsfile.mode_loosens(self.state, appsfile.with_mode(self.state, mode, until)):
            new = appsfile.with_mode(self.state, mode, until)
            self._set(new, tool="mode", summary=t("policy.log.mode", mode=label), decided_by="user")
            return {"message": t("policy.mode.now", mode=label), "mode": mode.value, "until": until}
        # Looser at some moment (a looser mode, or a later or removed deadline). If it is
        # stricter right now, that part applies at once, keeping the current deadline.
        done = ""
        if MODE_RANK[mode] > MODE_RANK[self.state.mode] and self.state.mode_until is not None:
            part = mode_label(mode, self.state.mode_until)
            self._set(
                appsfile.with_mode(self.state, mode, self.state.mode_until),
                tool="mode",
                summary=t("policy.log.mode", mode=part),
                decided_by="user",
            )
            done = t("policy.mode.now", mode=part)
        if peer is not None and peer.from_jarvis:
            self._log_refused("mode", t("policy.log.mode", mode=label), "from_jarvis")
            raise errors.from_jarvis()

        def make(state: PolicyState) -> PolicyState:
            return appsfile.with_mode(state, mode, until)

        await self._confirm(
            t("policy.confirm.title_mode", mode=name),
            t("policy.change.mode", old=old, new=label),
            make,
            t("policy.log.mode", mode=label),
            tool="mode",
        )
        message = " ".join(m for m in (done, t("policy.mode.click", mode=label)) if m)
        return {"message": message, "pending": True, "mode": self.state.mode.value}

    async def change_app(
        self,
        name: str,
        permission: AppPermission | None,
        *,
        site: bool = False,
        peer: PeerInfo | None = None,
        clicked: bool = False,
    ) -> dict[str, Any]:
        """One app or site; ``None`` removes it (the app is new again). See ``change_permissions``."""
        table = {name: permission}
        return await self.change_permissions({} if site else table, table if site else {}, peer=peer, clicked=clicked)

    async def change_permissions(
        self,
        apps: Mapping[str, AppPermission | None],
        sites: Mapping[str, AppPermission | None],
        *,
        peer: PeerInfo | None = None,
        clicked: bool = False,
        first_run: bool = False,
    ) -> dict[str, Any]:
        """``apps set``: tightening applies now; loosening waits for one click for all.

        ``clicked``: in-process callers that already got the user's click on their own
        notification (the new-app question, the tray menu); never set from the socket.
        ``first_run``: the first analysis, accepted without a click only while no app or
        site was ever set (the user is answering the setup screen in their terminal)."""
        self.refresh()
        pristine = first_run and not self.state.apps and not self.state.sites
        changes: list[Change] = []
        for kind, wanted, current in (("app", apps, self.state.apps), ("site", sites, self.state.sites)):
            for key, perm in wanted.items():
                if current.get(key) != perm:
                    looser = permission_loosens(current.get(key), perm, site=kind == "site")
                    changes.append(Change(kind, key, current.get(key), perm, looser))
        if not changes:
            return {"message": t("policy.app.unchanged"), "changed": 0}
        tight = [c for c in changes if not c.looser]
        loose = [c for c in changes if c.looser]
        if tight:
            what = "; ".join(self._describe(c) for c in tight)
            self._set(appsfile.apply(self.state, tight), tool="apps", summary=what, decided_by="user")
            for c in tight:
                self.new_apps.pop(c.key, None)
        done = t("policy.app.now", what="; ".join(self._describe(c) for c in tight)) if tight else ""
        if not loose:
            return {"message": done, "changed": len(tight)}
        what = "; ".join(self._describe(c) for c in loose)
        if peer is not None and peer.from_jarvis:
            self._log_refused("apps", what, "from_jarvis")
            raise errors.from_jarvis()
        if clicked or pristine:
            self._set(
                appsfile.apply(self.state, loose),
                tool="apps",
                summary=what,
                decided_by="user:click" if clicked else "user",
            )
            for c in loose:
                self.new_apps.pop(c.key, None)
            return {"message": t("policy.app.now", what=what), "changed": len(changes)}

        def make(state: PolicyState) -> PolicyState:
            for c in loose:
                self.new_apps.pop(c.key, None)
            table = {"app": state.apps, "site": state.sites}
            return appsfile.apply(state, [replace(c, old=table[c.kind].get(c.key)) for c in loose])

        title = (
            t("policy.confirm.title_app", target=loose[0].key)
            if len(loose) == 1
            else t("policy.confirm.title_apps", n=len(loose))
        )
        await self._confirm(title, what, make, what)
        message = " ".join(m for m in (done, t("policy.app.click", what=what)) if m)
        return {"message": message, "pending": True, "changed": len(tight)}

    def _log_refused(self, tool: str, summary: str, by: str) -> None:
        row = self.log.insert(
            turn_id=None,
            tool=tool,
            app=None,
            category=Category.SEND_CHANGE,
            decision=Decision.REFUSED,
            decided_by=by,
            summary=summary,
            undo=None,
            ok=None,
        )
        self.log.publish(action_line(row))

    # ================================================================= facts

    def _app_state(self, action: Action) -> AppState:
        states = [AppState.NONE]
        if action.app:
            perm = self.state.apps.get(action.app)
            states.append(AppState(perm.value) if perm else AppState.NEW)
        site = self._site_permission(action.site)
        if site is not None:
            states.append(AppState(site.value))
        elif action.site is None and action.window and action.app and is_browser(action.app):
            # The tab's address is unknown (the bar is being edited, or the browser
            # backend is off): it could be a blocked site, so the app's own permission
            # does not let it through. Inside a request it runs; on its own it never does.
            states.append(AppState.ON_REQUEST)
        return max(states, key=lambda s: APP_RANK[s])

    def _rule(self, action: Action) -> tuple[Effect | None, str]:
        best: tuple[Effect | None, str] = (None, "")
        all_rules = [*self.state.rules, *(r for rs in self.extra_rules.values() for r in rs)]
        for rule in all_rules:
            server = action.details.get("server")
            if rule.matches(action.tool, action.app, action.site, action.category, server) and (
                best[0] is None or rule.effect > best[0]
            ):
                best = (rule.effect, rule.name)
        return best

    def _touches(self, action: Action) -> tuple[bool, bool]:
        """(touches Jarvis's own config, touches a file that runs on its own)."""
        raw = action.details.get("touches") or ()
        protected = autostart = False
        home = Path.home()
        for item in raw if isinstance(raw, (list, tuple)) else (raw,):
            path = Path(str(item)).expanduser()
            for root in appsfile.read_only_paths(self.paths):
                if path == root or root in path.parents:
                    protected = True
            text = path.as_posix()
            if path.name in AUTOSTART_FILES or "/.git/hooks" in text or text.startswith(".git/hooks"):
                autostart = True
            if any(path == home / d or (home / d) in path.parents for d in AUTOSTART_DIRS):
                autostart = True
        return protected, autostart

    def facts(self, action: Action, ctx: RequestContext) -> tuple[Action, Facts]:
        protected, autostart = self._touches(action)
        if autostart:
            action = action.stricter(Category.SENSITIVE)
        if protected:
            action = action.stricter(Category.USER_ONLY)  # the harness alone writes its config
        app = self._app_state(action)
        rule, rule_name = self._rule(action)
        suggestion = AppState.ON_REQUEST
        proactive = action.proactive or ctx.proactive
        if app is AppState.NEW and action.app and not proactive:
            # The watcher's reads never put an app on the "waiting" row (it is refused anyway).
            self.new_apps.setdefault(action.app, self.clock())
            suggestion = AppState(self.suggest(action.app).value)
        return action, Facts(
            mode=self.state.mode,
            category=action.category,
            app=app,
            proactive=proactive,
            external_text=action.external_text or ctx.external_text,
            rule=rule,
            rule_name=rule_name,
            locked=self.locked is True or (self.locked is None and ctx.origin is Origin.VOICE),
            sound_command=action.tool == "run"
            and action.category.rank <= Category.EDIT.rank  # shell counts wpctl/playerctl as edit
            and is_sound_command(str(action.fields.get("Command", ""))),
            question_open=self.questions.any(),
            hands=action.tool == "act",
            private=bool(action.details.get("private")),
            login_site_approved=bool(action.site) and action.site in self.state.logins,
            new_app_suggestion=suggestion,
        )

    # ================================================================= PolicyEngine

    async def authorize(self, action: Action, ctx: RequestContext) -> Verdict:
        self.refresh()
        self.check_deadline()
        action, facts = self.facts(action, ctx)
        plan = decide(facts)
        cat = action.category
        if plan.effect is Effect.DO:
            if plan.inform_new_app and action.app and action.app not in self.informed_new_apps:
                # Told once per app (plan 341); the app stays new, so the screen still lists it.
                self.informed_new_apps.add(action.app)
                if self.bus is not None:
                    self.bus.post(Say(turn_id=ctx.turn_id, text=t("policy.new_app_auto", app=action.app)))
            by = "proactive" if facts.proactive else plan.by
            return Verdict(True, Decision.AUTO, by, category=cat)
        if plan.effect is Effect.USER_ONLY:
            return Verdict(False, Decision.USER_ONLY, "user_only", reason=t("policy.reason.user_only"), category=cat)
        if plan.effect is Effect.REFUSE:
            return Verdict(False, Decision.REFUSED, plan.by, reason=self._reason(plan, action), category=cat)
        if plan.effect is Effect.COUNTDOWN:
            go = await self._countdown(action, ctx)
            if go:
                return Verdict(True, Decision.COUNTDOWN, plan.by, category=cat)
            # Its own decided_by, so ``record`` shows the cancel live (the countdown has no line).
            return Verdict(False, Decision.REFUSED, "user:cancel", reason=t("policy.reason.cancelled"), category=cat)
        return await self._ask_user(action, ctx, plan)

    def _reason(self, plan: Plan, action: Action) -> str:
        return t(plan.reason or "policy.reason.rule", app=action.app or action.site or action.tool, rule=plan.by)

    def _granted(self, action: Action, ctx: RequestContext, plan: Plan) -> bool:
        token = action.details.get("approved")
        grant = self._grants.get(str(token)) if token else None
        if grant is None or grant.expires < self.clock():
            return False
        if action.category.rank > grant.max_category.rank:
            return False
        if "external_text" in plan.asks and not grant.covers_external_text:
            return False
        if grant.turn_id is not None:
            return grant.turn_id == ctx.turn_id
        # Approved before its turn existed (the end-of-meeting list): each listed item
        # covers one MCP write to its server, no stricter than the item, then it is used.
        # The list only adds (minutes, tasks), and the save turn read other people's words:
        # an update or delete under it asks (plan 1107-1108, "a lista ... que você aprova").
        server = action.details.get("server")
        if action.tool != "mcp" or not only_adds(action):
            return False
        for i, (item_server, category) in enumerate(grant.items):
            if server == item_server and action.category.rank <= category.rank:
                del grant.items[i]
                return True
        return False

    async def _ask_user(self, action: Action, ctx: RequestContext, plan: Plan) -> Verdict:
        cat = action.category
        if self._granted(action, ctx, plan):
            return Verdict(True, Decision.ASKED, "user:list", category=cat)
        question = asking.question_for(action, timeout=self.ask_timeout)
        answer = await self._ask(ctx.ask, question, ctx, summary=action.summary)
        if answer.yes:
            if cat is Category.LOGIN and action.site and action.site not in self.state.logins:
                # "Fills in on the sites you already approved" (auto mode, plan 368-370).
                logins = self.state.logins | {action.site}
                self._set(
                    replace(self.state, logins=logins),
                    tool="apps",
                    summary=t("policy.change.login", site=action.site),
                    decided_by="user",
                )
            return Verdict(True, Decision.ASKED, "user", category=cat)
        if answer.timed_out:
            return Verdict(False, Decision.REFUSED, "timeout", reason=t("policy.reason.timeout"), category=cat)
        return Verdict(False, Decision.REFUSED, "user", reason=t("policy.reason.said_no"), category=cat)

    async def _ask(
        self, channel: AskChannel, question: Question, ctx: RequestContext, *, summary: str = ""
    ) -> asking.Answer:
        ask_id = next(self._ask_ids)
        self.questions.opened(ask_id, question.timeout)
        if self.bus is not None:
            self.bus.post(
                AskStarted(
                    ask_id=ask_id,
                    turn_id=ctx.turn_id,
                    title=question.title,
                    fields=dict(question.fields),
                    timeout=question.timeout,
                )
            )
        try:
            answer = await asking.ask(channel, question, ctx.cancel)
        finally:
            self.questions.closed(ask_id)
        if self.bus is not None:
            self.bus.post(AskAnswered(ask_id=ask_id, value=answer.value, timed_out=answer.timed_out))
        if question.options == ("yes", "no"):
            text = self.safe(summary or question.title)
            self.log.publish(line(self.clock(), "asked", text, answer_text(answer.value, answer.timed_out)))
        return answer

    async def _countdown(self, action: Action, ctx: RequestContext) -> bool:
        ask_id = next(self._ask_ids)
        self.questions.opened(ask_id, self.countdown_seconds)
        try:
            return await asking.countdown(ctx.ask, action, ctx.cancel, seconds=self.countdown_seconds)
        finally:
            self.questions.closed(ask_id)

    async def record(self, action: Action, verdict: Verdict, outcome: Outcome | None, ctx: RequestContext) -> None:
        summary = outcome.summary if outcome is not None and outcome.summary else action.summary
        undo: Mapping[str, Any] | None = None
        if outcome is not None and outcome.ok:
            undo = outcome.undo if outcome.undo is not None else action.undo
        if (undoing := UNDOING.get()) is not None:
            undo = {"undoing": undoing}  # a step of ``jarvis undo``: not undone in turn
        row = self.log.insert(
            turn_id=ctx.turn_id,
            tool=action.tool,
            app=action.app or action.site,
            category=verdict.category or action.category,
            decision=verdict.decision,
            decided_by=verdict.decided_by,
            summary=self.safe(summary),
            undo=undo,
            ok=None if outcome is None else outcome.ok,
        )
        if not (verdict.decision is Decision.REFUSED and verdict.decided_by in ("user", "timeout")):
            # A "no" was already shown live when the question was answered.
            self.log.publish(action_line(row, proactive=action.proactive or ctx.proactive))

    def safe(self, text: str) -> str:
        try:
            return self.redact(text)
        except errors.JarvisError:  # the vault filter is not running: use the local one
            return fallback_redact(text)

    # ================================================================= lists

    async def approve_list(
        self, title: str, items: Sequence[Action], ctx: RequestContext, *, meeting: bool = False
    ) -> str | None:
        """One yes for a list of steps shown together (a recipe, the end-of-meeting list).
        Returns a token for ``Action.details["approved"]``; None when the answer is no.
        Only the end-of-meeting list also covers text written by someone else."""
        if not items or any(a.category is Category.USER_ONLY for a in items):
            return None
        fields = {f"{i + 1}.": a.summary for i, a in enumerate(items)}
        answer = await self._ask(ctx.ask, Question(title, fields, ("yes", "no"), self.ask_timeout), ctx)
        if not answer.yes:
            return None
        token = secrets.token_urlsafe(12)
        top = max((a.category for a in items), key=lambda c: c.rank)
        mcp = [(a.app, a.category) for a in items if a.tool == "mcp" and a.app]
        self._grants[token] = Grant(ctx.turn_id, top, meeting, self.clock() + GRANT_SECONDS, mcp)
        return token

    # ================================================================= events

    def on_ask_started(self, ev: AskStarted) -> None:
        if ev.ask_id < OWN_ASK_IDS:
            self.questions.opened(("other", ev.ask_id), ev.timeout)
            self._other_asks[ev.ask_id] = ev.title

    def on_ask_answered(self, ev: AskAnswered) -> None:
        if ev.ask_id < OWN_ASK_IDS:
            self.questions.closed(("other", ev.ask_id))
            title = self._other_asks.pop(ev.ask_id, "")
            if title:
                self.log.publish(line(ev.at, "asked", self.safe(title), answer_text(ev.value, ev.timed_out)))


def mode_label(mode: Mode, until: float | None) -> str:
    name = t(f"mode.{mode.value}")
    return t("policy.mode_for", mode=name, time=hhmm(until)) if until else name


def hhmm(at: float | None) -> str:
    return time.strftime("%H:%M", time.localtime(at)) if at else ""
