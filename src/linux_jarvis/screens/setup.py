"""First analysis screen (plan 287-307; P1, P2, P3). Owner: setup (K05).

    Hi! I am going to get to know your PC. This analysis stays here.

      ✓ Ubuntu 24.04, GNOME 46, Wayland
      ✓ Claude Code connected to your account
      ✓ App reading on
      ✓ Microphone ready, Antonio's voice
      ✓ 35 apps found

      Allowed                  Firefox, VS Code, Terminal and 19 more
      Only when I ask          WhatsApp, Slack, Evolution and 4 more
      Blocked                  Bitwarden, GnuCash and 4 more

      Mode      Careful   [Balanced]      Autonomous

      Enter accepts all       A app by app      Esc later

Enter saves every suggestion and the mode; A opens the app-by-app list (``screens/apps.py``)
starting from the suggestions; Esc saves nothing, so nothing is allowed and each app is
asked about when it opens. The analysis comes from the daemon (``setup``), the answers go
to policy (``apps`` set, then ``mode``).

Sites go in the same ``apps`` set (plan 329-330): known webmail and chat hosts start as
"only when I ask" and known banks and finance as blocked (``STARTING_SITES``), so an
allowed browser never looks on its own at an inbox or a bank page. The A list shows them
after the apps.

Run again (``jarvis setup``) once apps.toml has answers, the screen starts from them: only
apps without an answer get a suggestion, and only what differs is sent, with
``first_run=false``. Policy then applies tightening at once and holds loosening (and a
looser mode) for the click on its notification; the screen prints policy's message. A
starting site without an answer in apps.toml is sent too (always a tightening).
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any, ClassVar

from rich.console import Group
from rich.table import Table
from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding, BindingType
from textual.widgets import Static

from linux_jarvis import errors, i18n
from linux_jarvis.i18n import t
from linux_jarvis.paths import Paths
from linux_jarvis.screens import apps as apps_screen
from linux_jarvis.screens.apps import PERMISSIONS, STYLES, Call, Row

MODES = ("careful", "balanced", "auto")
DEFAULT_MODE = "balanced"
SHOWN_NAMES = 3

#: Sites the first answer sets (plan 329-330: banks start blocked, e-mail in the browser only
#: when you ask). A key covers its subdomains (``integrations/browser/sites.py``).
#: shortcut: a fixed list of well-known hosts; any other site follows the browser's line until
#: the user says "never look at this site" (plan 330). Evolve by adding hosts here.
_WEBMAIL_AND_CHAT = (
    "mail.google.com", "outlook.live.com", "outlook.office.com", "outlook.office365.com", "mail.yahoo.com",
    "mail.proton.me", "app.tuta.com", "web.whatsapp.com", "web.telegram.org", "messenger.com", "discord.com",
    "slack.com", "teams.microsoft.com", "teams.live.com",
)  # fmt: skip
_BANKS_AND_FINANCE = (
    "bb.com.br", "itau.com.br", "bradesco.com.br", "santander.com.br", "caixa.gov.br", "nubank.com.br",
    "inter.co", "bancointer.com.br", "c6bank.com.br", "sicoob.com.br", "sicredi.com.br", "banrisul.com.br",
    "original.com.br", "btgpactual.com", "xpi.com.br", "rico.com.vc", "clear.com.br", "nuinvest.com.br",
    "mercadopago.com.br", "picpay.com", "pagbank.com.br", "paypal.com", "wise.com", "revolut.com",
    "chase.com", "bankofamerica.com", "wellsfargo.com",
)  # fmt: skip
STARTING_SITES: dict[str, str] = {
    **dict.fromkeys(_WEBMAIL_AND_CHAT, "on_request"),
    **dict.fromkeys(_BANKS_AND_FINANCE, "blocked"),
}

i18n.register(
    "screens.setup",
    {
        "en": {
            "setup.hello": "Hi! I am going to get to know your PC. This analysis stays here.",
            "setup.system": "{os} {version}, GNOME {gnome}, {session}",
            "setup.system.bad": "{os} {version}, {desktop}, {session}: {name} needs GNOME on Wayland",
            "setup.claude.ok": "Claude Code connected to your account",
            "setup.claude.missing": "Claude Code not found: curl -fsSL https://claude.ai/install.sh | bash",
            "setup.claude.old": "Claude Code {version} is too old: claude update",
            "setup.claude.login": "Claude Code is not signed in: claude auth login",
            "setup.a11y.ok": "App reading on",
            "setup.a11y.off": "App reading off: {slug} doctor turns it on",
            "setup.mic.ok": "Microphone ready, {voice}'s voice",
            "setup.mic.ok_novoice": "Microphone ready",
            "setup.mic.none": "No microphone found: you can still type requests",
            "setup.apps": "{n} apps found",
            "setup.more": "{names} and {n} more",
            "setup.none": "none",
            "setup.mode": "Mode",
            "setup.keys": "Enter accepts all       A app by app      Esc later",
            "setup.saved": "Done: {allowed} allowed, {on_request} only when you ask, {blocked} blocked.",
            "setup.saved.mode": "Mode {mode}.",
            "setup.later": "Nothing is allowed for now; {name} asks when each app opens. To choose: {slug} setup",
        },
        "pt": {
            "setup.hello": "Oi! Vou conhecer o seu PC. Esta análise não sai daqui.",
            "setup.system": "{os} {version}, GNOME {gnome}, {session}",
            "setup.system.bad": "{os} {version}, {desktop}, {session}: o {name} precisa do GNOME no Wayland",
            "setup.claude.ok": "Claude Code conectado à sua conta",
            "setup.claude.missing": "Claude Code não encontrado: curl -fsSL https://claude.ai/install.sh | bash",
            "setup.claude.old": "Claude Code {version} é antigo demais: claude update",
            "setup.claude.login": "O Claude Code saiu da sua conta: claude auth login",
            "setup.a11y.ok": "Leitura de apps ligada",
            "setup.a11y.off": "Leitura de apps desligada: {slug} doctor liga",
            "setup.mic.ok": "Microfone pronto, voz do {voice}",
            "setup.mic.ok_novoice": "Microfone pronto",
            "setup.mic.none": "Nenhum microfone encontrado: dá para pedir por texto",
            "setup.apps": "{n} apps encontrados",
            "setup.more": "{names} e mais {n}",
            "setup.none": "nenhum",
            "setup.mode": "Modo",
            "setup.keys": "Enter aceita tudo       A vê app por app      Esc deixa para depois",
            "setup.saved": "Pronto: {allowed} liberados, {on_request} só quando você pedir, {blocked} bloqueados.",
            "setup.saved.mode": "Modo {mode}.",
            "setup.later": "Nada fica liberado por enquanto; o {name} pergunta quando cada app abrir. Para escolher: {slug} setup",  # noqa: E501
        },
    },
)


def _session(name: str) -> str:
    return {"wayland": "Wayland", "x11": "X11"}.get(name, name or "?")


def check_lines(data: dict[str, Any], voice: str) -> list[tuple[bool, str]]:
    """The ✓/✗ lines of the screen, from the analysis."""
    sysf = data.get("system", {})
    claude = data.get("claude", {})
    audio = data.get("audio", {})
    gnome = str(sysf.get("gnome") or "?")
    gnome_major = gnome.split(".")[0]
    good = sysf.get("session") == "wayland" and "gnome" in str(sysf.get("desktop", "")).lower()
    if good:
        system = (True, t("setup.system", os=sysf.get("os", "Linux"), version=sysf.get("os_version", ""),
                          gnome=gnome_major, session=_session(sysf.get("session", ""))))  # fmt: skip
    else:
        system = (False, t("setup.system.bad", os=sysf.get("os", "Linux"), version=sysf.get("os_version", ""),
                           desktop=sysf.get("desktop") or "?", session=_session(sysf.get("session", ""))))  # fmt: skip
    if not claude.get("installed"):
        claude_line = (False, t("setup.claude.missing"))
    elif not claude.get("version_ok"):
        claude_line = (False, t("setup.claude.old", version=claude.get("version", "?")))
    elif not claude.get("logged_in"):
        claude_line = (False, t("setup.claude.login"))
    else:
        claude_line = (True, t("setup.claude.ok"))
    a11y = (True, t("setup.a11y.ok")) if sysf.get("accessibility") else (False, t("setup.a11y.off"))
    if audio.get("microphones"):
        mic = (True, t("setup.mic.ok", voice=voice) if voice else t("setup.mic.ok_novoice"))
    else:
        mic = (False, t("setup.mic.none"))
    return [system, claude_line, a11y, mic, (True, t("setup.apps", n=len(data.get("apps", []))))]


def names_line(names: list[str]) -> str:
    if not names:
        return t("setup.none")
    if len(names) <= SHOWN_NAMES:
        return ", ".join(names)
    return t("setup.more", names=", ".join(names[:SHOWN_NAMES]), n=len(names) - SHOWN_NAMES)


def suggestion_rows(data: dict[str, Any], saved: dict[str, str] | None = None) -> list[Row]:
    """One row per app found: the answer in apps.toml when there is one, else the suggestion.
    ``original`` is the saved answer ("" when none), so ``Row.changed`` is what to send."""
    saved = saved or {}
    rows = []
    for a in data.get("apps", []):
        key = str(a["id"])
        old = str(saved.get(key) or "")
        perm = old if old in PERMISSIONS else str(a["suggestion"])
        rows.append(Row(key, str(a.get("name") or key), perm, old, "", rank=float(a.get("score", 0))))
    return rows


def site_rows(saved: dict[str, str] | None = None) -> list[Row]:
    """The saved sites plus every starting site without an answer, by host. As for apps,
    ``original`` is the saved answer, so a starting site not yet in apps.toml is a change."""
    saved = saved or {}
    rows = []
    for host in sorted({**STARTING_SITES, **saved}):
        old = str(saved.get(host) or "")
        perm = old if old in PERMISSIONS else STARTING_SITES.get(host, "")
        rows.append(Row(host, host, perm, old, t("apps.used.site"), site=True))
    return rows


def render_summary(data: dict[str, Any], voice: str, mode: str, rows: list[Row] | None = None) -> Group:
    rows = rows if rows is not None else suggestion_rows(data)
    parts: list[Any] = [Text(t("setup.hello")), Text()]
    for ok, text in check_lines(data, voice):
        line = Text("  ")
        line.append("✓ " if ok else "✗ ", style="green" if ok else "red")
        line.append(text)
        parts.append(line)
    parts.append(Text())
    table = Table.grid(padding=(0, 2))
    table.add_column(width=22, no_wrap=True)
    table.add_column(width=52, no_wrap=True, overflow="ellipsis")
    for perm in PERMISSIONS:
        names = [r.name for r in rows if r.permission == perm]
        table.add_row(Text("  " + t(f"perm.{perm}"), style=STYLES[perm]), names_line(names))
    parts += [table, Text()]
    mode_line = Text("  " + t("setup.mode").ljust(10))
    for m in MODES:
        label = t(f"mode.{m}")
        mode_line.append(f"[{label}]" if m == mode else f" {label} ", style="bold reverse" if m == mode else "")
        mode_line.append("   ")
    parts += [mode_line, Text(), Text("  " + t("setup.keys"), style="dim")]
    return Group(*parts)


class FirstRunApp(App[str]):
    """Returns "saved", "later" or "apps" (the user pressed A and then saved there)."""

    CSS = """
    Screen { background: ansi_default; }
    #summary { padding: 1 1; }
    """
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("left", "mode(-1)", show=False, priority=True),
        Binding("right", "mode(1)", show=False, priority=True),
        Binding("enter", "accept", show=False, priority=True),
        Binding("a", "one_by_one", show=False),
        Binding("A", "one_by_one", show=False),
        Binding("escape", "later", show=False, priority=True),
    ]

    def __init__(self, data: dict[str, Any], voice: str, call: Call, policy: dict[str, Any] | None = None) -> None:
        """``policy``: the reply of ``apps list`` (current answers and mode); None on a fresh install."""
        super().__init__(ansi_color=True)
        policy = policy or {}
        self.data = data
        self.voice = voice
        self.daemon = call
        self.pristine = not policy.get("apps") and not policy.get("sites")
        mode = str(policy.get("mode") or DEFAULT_MODE)
        self.mode_in_force = mode if mode in MODES else DEFAULT_MODE
        self.chosen_mode = self.mode_in_force
        self.rows = suggestion_rows(data, policy.get("apps"))
        self.sites = site_rows(policy.get("sites"))
        self.apps_reply: dict[str, Any] | None = None
        self.mode_reply: dict[str, Any] | None = None
        self.error: errors.JarvisError | None = None

    def compose(self) -> ComposeResult:
        yield Static(id="summary")

    def on_mount(self) -> None:
        self.refresh_view()

    def refresh_view(self) -> None:
        self.query_one("#summary", Static).update(render_summary(self.data, self.voice, self.chosen_mode, self.rows))

    def action_mode(self, step: int) -> None:
        self.chosen_mode = MODES[(MODES.index(self.chosen_mode) + step) % len(MODES)]
        self.refresh_view()

    def save(self, rows: list[Row]) -> bool:
        apps = {r.key: r.permission for r in rows if r.changed and r.permission in PERMISSIONS}
        sites = {r.key: r.permission for r in self.sites if r.changed and r.permission in PERMISSIONS}
        try:
            if apps or sites:
                self.apps_reply = (
                    self.daemon("apps", action="set", apps=apps, sites=sites, first_run=self.pristine) or {}
                )
            self.save_mode()
        except errors.JarvisError as exc:
            self.error = exc
            return False
        self.rows = rows
        return True

    def save_mode(self) -> None:
        if self.chosen_mode != self.mode_in_force:
            self.mode_reply = self.daemon("mode", mode=self.chosen_mode) or {}

    def action_accept(self) -> None:
        self.exit("saved" if self.save(self.rows) else "failed")

    def action_later(self) -> None:
        self.exit("later")

    def action_one_by_one(self) -> None:
        self.exit("apps")


def counts(rows: list[Row]) -> dict[str, int]:
    return {p: sum(r.permission == p for r in rows) for p in PERMISSIONS}


def saved_text(app: FirstRunApp) -> str:
    """What to print after saving. A change policy holds for the click is not reported as
    done: policy's own message (what applied now, what waits) is printed instead."""
    apps, mode = app.apps_reply or {}, app.mode_reply or {}
    lines = []
    done = t("setup.saved", **counts(app.rows))
    if apps.get("pending"):
        lines.append(str(apps.get("message") or ""))
        done = ""
    if mode.get("pending"):
        lines += [done, str(mode.get("message") or "")]
    else:
        lines.append(f"{done} {t('setup.saved.mode', mode=t(f'mode.{app.chosen_mode}'))}".strip())
    return "\n".join(line for line in lines if line)


def run(paths: Paths, call: Call | None = None) -> int:
    """Show the analysis and let the user accept or change permissions. Exit code."""
    call = call or apps_screen.default_call
    reply = call("setup", refresh=True) or {}
    data = reply.get("analysis") or {}
    app = FirstRunApp(data, str(reply.get("voice") or ""), call, call("apps", action="list") or {})
    outcome = app.run()
    if outcome == "apps":
        rows = [replace(r) for r in app.rows + app.sites]
        one = apps_screen.AppsApp(rows, call, first_run=app.pristine)
        code = one.run() or 0
        if one.error is not None:
            raise one.error
        if code != 0:
            print(later_text(app))
            return 0
        app.apps_reply = one.save_result
        app.save_mode()
        app.rows = [r for r in rows if not r.site]
        app.sites = [r for r in rows if r.site]
        outcome = "saved"
    if outcome == "failed" and app.error is not None:
        raise app.error
    if outcome == "saved":
        print(saved_text(app))
        return 0
    print(later_text(app))
    return 0


def later_text(app: FirstRunApp) -> str:
    """Esc: on a fresh install nothing is allowed; on a re-run the saved answers stay."""
    return t("setup.later") if app.pristine else t("apps.saved.none")


def first_run_pending(paths: Paths) -> bool:
    """True until the user answered the first analysis (apps.toml exists after it)."""
    return not paths.apps_file.exists()
