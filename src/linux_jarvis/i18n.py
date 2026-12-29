"""Tiny translation helper: English first, Brazilian Portuguese when the Ubuntu locale is pt.

Usage::

    from linux_jarvis.i18n import t, register
    register("shell", {"en": {"shell.trash": "Moved {n} files to the trash."},
                       "pt": {"shell.trash": "Mandei {n} arquivos para a lixeira."}})
    t("shell.trash", n=3)

Each module keeps its own catalog next to its code and calls ``register`` at import
time; this file only holds the strings the foundation itself shows. Keys are
namespaced with the module name. Missing Portuguese falls back to English, a missing
key falls back to the key itself (so a typo is visible, never a crash).

Stdlib only (used by the ``stop``/``mute`` fast path). Owner: foundation (K02).
"""

from __future__ import annotations

import os
from collections.abc import Mapping

from linux_jarvis import brand

SUPPORTED = ("en", "pt")

_catalogs: dict[str, dict[str, str]] = {"en": {}, "pt": {}}
_language: str | None = None


def detect(env: Mapping[str, str] | None = None) -> str:
    """Language from the locale environment (LC_ALL > LC_MESSAGES > LANG > LANGUAGE)."""
    env = os.environ if env is None else env
    for var in ("LC_ALL", "LC_MESSAGES", "LANG", "LANGUAGE"):
        value = env.get(var, "")
        if value and value not in ("C", "POSIX", "C.UTF-8"):
            return "pt" if value.lower().startswith("pt") else "en"
    return "en"


def set_language(choice: str | None) -> str:
    """Apply the ``language`` option ("auto", "pt" or "en"). Returns the effective language."""
    global _language
    _language = choice if choice in SUPPORTED else detect()
    return _language


def language() -> str:
    return _language or set_language("auto")


def register(namespace: str, catalog: Mapping[str, Mapping[str, str]]) -> None:
    """Add a module's strings. ``catalog`` maps language -> key -> template."""
    for lang, strings in catalog.items():
        if lang not in SUPPORTED:
            raise ValueError(f"unsupported language {lang!r} in catalog {namespace!r}")
        _catalogs[lang].update(strings)


def t(key: str, /, **params: object) -> str:
    """Translate ``key`` and fill ``{params}``.

    ``{name}`` (product name) and ``{slug}`` (command name) are always available,
    so catalogs never hard-code the brand.
    """
    template = _catalogs[language()].get(key) or _catalogs["en"].get(key) or key
    try:
        return template.format_map(_Params(name=brand.NAME, slug=brand.SLUG, **params))
    except (IndexError, ValueError):
        return template


class _Params(dict[str, object]):
    """A missing parameter stays visible as ``{param}`` instead of failing."""

    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


register(
    "core",
    {
        "en": {
            # errors.py
            "error.what": "What happened: {what}",
            "error.fix": "How to fix: {fix}",
            "error.daemon_not_running.what": "{name} is not running.",
            "error.daemon_not_running.fix": "Start it with: {slug}",
            "error.daemon_busy.what": "{name} did not answer in {seconds} s.",
            "error.daemon_busy.fix": "Check it with: {slug} doctor. If it stays stuck: systemctl --user restart {slug}",
            "error.protocol.what": "{name} answered something this command does not understand.",
            "error.protocol.fix": "Update so the command and the service match: {slug} update",
            "error.not_built.what": "{feature} is not part of this build yet.",
            "error.not_built.fix": "Update when a new version is out: {slug} update",
            "error.unknown_command.what": "The service does not know the command '{cmd}'.",
            "error.unknown_command.fix": "See the commands with: {slug} --help",
            "error.config_invalid.what": "config.toml has an error: {detail}",
            "error.config_invalid.fix": "Fix that line in {path}, or delete the file: every option has a default.",
            "error.from_jarvis.what": "Loosening permissions is refused when the request comes from {name} or one of its terminals.",
            "error.from_jarvis.fix": "Run the command yourself in your own terminal, or use the tray icon.",
            "error.already_running.what": "{name} is already running.",
            "error.already_running.fix": "Use it as it is, or turn it off first: {slug} quit",
            "error.internal.what": "Something inside {name} failed: {detail}",
            "error.internal.fix": "Run {slug} doctor --report and attach the file to an issue.",
            "error.newer_database.what": "The database was changed by a newer version of {name} ({current} > {latest}).",
            "error.newer_database.fix": "Update again with: {slug} update, or put back the copy jarvis.db.v{latest}-*.bak next to it.",
            "error.start_failed.what": "{name} did not start within {seconds} s.",
            "error.start_failed.fix": "See why in {log}, or run: {slug} doctor",
            "error.bad_argument.what": "{detail}",
            "error.bad_argument.fix": "See the options with: {slug} {cmd} --help",
            # status and short lines
            "state.on": "On",
            "state.on_for": "On for {duration}",
            "state.off": "Off",
            "state.starting": "Starting…",
            "state.started_line": "On. Mode {mode}, watching every {interval}.",
            "state.started_line_nowatch": "On. Mode {mode}, not watching.",
            "state.started_line_min": "On.",
            "status.today_line": "Today: {requests} requests, {offers} offers, {refused} refused",
            "cli.talk": "Listening for your request.",
            "cli.not_running_quit": "{name} was not running.",
            "cli.first_run_later": "Run {slug} setup to choose what each app allows.",
            "cli.doctor.fix_now": "Fix it now?",
            "cli.doctor.report_saved": "Report saved to {path}",
            "cli.ask.fields": "  {key}: {value}",
            "cli.rules.created": "Created {path}",
            "cli.mcp.tools": "{n} tools",
            "cli.empty_pipe.what": "Nothing came through the pipe.",
            "cli.empty_pipe.fix": 'Pipe the request itself, e.g.: echo "open the project" | {slug} --json',
            "status.mode": "Mode",
            "status.microphone": "Microphone",
            "status.watch": "Watch",
            "status.listening": "Listening",
            "status.claude": "Claude",
            "status.mcps": "MCPs",
            "status.reminders": "Reminders",
            "status.waiting": "Waiting",
            "status.today": "Today",
            "status.problems": "Problems",
            "status.not_built": "not built yet",
            "status.failed": "failed to start ({slug} doctor)",
            "status.unknown": "unknown",
            "mode.careful": "Careful",
            "mode.balanced": "Balanced",
            "mode.auto": "Autonomous",
            "level.ok": "ok",
            "level.warn": "warning",
            "level.error": "error",
            "level.off": "off",
            "cli.stopped": "Stopped.",
            "cli.muted": "Microphone closed.",
            "cli.unmuted": "Microphone open.",
            "cli.quit": "{name} is off.",
            "cli.cancelled": "Cancelled.",
            "cli.ask.yes_no": "[y/N]",
            "cli.ask.timeout": "No answer in {seconds} s: counted as no.",
            "cli.request.done": "Done.",
            "cli.request.failed": "It did not work.",
            "duration.h_min": "{h} h {m} min",
            "duration.min": "{m} min",
            "duration.s": "{s} s",
            "doctor.ok": "ok",
            "doctor.service": "Service and socket",
            "doctor.fail": "problem",
            "feature.ask": "Requests by text",
            "feature.talk": "Voice requests",
            "feature.mode": "Permission modes",
            "feature.apps": "App permissions",
            "feature.log": "The action log",
            "feature.undo": "Undo",
            "feature.listen": "Listening to apps",
            "feature.watch": "The proactive look",
            "feature.memory": "Memory",
            "feature.mcp": "MCP servers",
            "feature.rules": "Rules",
            "feature.setup": "The first analysis",
            "feature.doctor_report": "The doctor report",
            "feature.hook": "Claude Code in terminals",
            "feature.reminders": "Reminders",
            "feature.shell": "Commands and terminals",
            "feature.desktop": "Reading and using apps",
            "feature.vault": "Login from the password vault",
            "feature.secrets": "The password filter",
            "feature.browser": "Browser tab addresses",
            "feature.capture": "Listening to apps",
            "feature.recipes": "Recipes",
            "feature.schedule": "Reminders",
            "feature.brain": "The Claude connection",
            "feature.stt": "Speech-to-text for listened apps",
            "feature.updating": "Updating",
            "feature.setup_screen": "The first analysis",
            "feature.apps_screen": "The app permission screen",
            "feature.memory_screen": "The memory screen",
        },
        "pt": {
            "error.what": "O que houve: {what}",
            "error.fix": "Como consertar: {fix}",
            "error.daemon_not_running.what": "O {name} não está ligado.",
            "error.daemon_not_running.fix": "Ligue com: {slug}",
            "error.daemon_busy.what": "O {name} não respondeu em {seconds} s.",
            "error.daemon_busy.fix": "Confira com: {slug} doctor. Se continuar travado: systemctl --user restart {slug}",
            "error.protocol.what": "O {name} respondeu algo que este comando não entende.",
            "error.protocol.fix": "Atualize para o comando e o serviço baterem: {slug} update",
            "error.not_built.what": "{feature}: ainda não faz parte desta versão.",
            "error.not_built.fix": "Atualize quando sair uma versão nova: {slug} update",
            "error.unknown_command.what": "O serviço não conhece o comando '{cmd}'.",
            "error.unknown_command.fix": "Veja os comandos com: {slug} --help",
            "error.config_invalid.what": "O config.toml tem um erro: {detail}",
            "error.config_invalid.fix": "Corrija essa linha em {path}, ou apague o arquivo: toda opção tem um valor padrão.",
            "error.from_jarvis.what": "Afrouxar permissões é recusado quando o pedido sai do {name} ou de um terminal dele.",
            "error.from_jarvis.fix": "Rode o comando você mesmo, no seu terminal, ou use o ícone na barra.",
            "error.already_running.what": "O {name} já está ligado.",
            "error.already_running.fix": "Use assim mesmo, ou desligue antes: {slug} quit",
            "error.internal.what": "Algo dentro do {name} falhou: {detail}",
            "error.internal.fix": "Rode {slug} doctor --report e anexe o arquivo a um problema no repositório.",
            "error.newer_database.what": "O banco de dados foi alterado por uma versão mais nova do {name} ({current} > {latest}).",
            "error.newer_database.fix": "Atualize de novo com: {slug} update, ou ponha de volta a cópia jarvis.db.v{latest}-*.bak ao lado dele.",
            "error.start_failed.what": "O {name} não ligou em {seconds} s.",
            "error.start_failed.fix": "Veja o motivo em {log}, ou rode: {slug} doctor",
            "error.bad_argument.what": "{detail}",
            "error.bad_argument.fix": "Veja as opções com: {slug} {cmd} --help",
            "state.on": "Ligado",
            "state.on_for": "Ligado há {duration}",
            "state.off": "Desligado",
            "state.starting": "Ligando…",
            "state.started_line": "Ligado. Modo {mode}, olhando a cada {interval}.",
            "state.started_line_nowatch": "Ligado. Modo {mode}, sem olhar.",
            "state.started_line_min": "Ligado.",
            "status.today_line": "Hoje: {requests} pedidos, {offers} sugestões, {refused} recusadas",
            "cli.talk": "Pode falar o seu pedido.",
            "cli.not_running_quit": "O {name} não estava ligado.",
            "cli.first_run_later": "Rode {slug} setup para escolher o que cada app permite.",
            "cli.doctor.fix_now": "Consertar agora?",
            "cli.doctor.report_saved": "Relatório salvo em {path}",
            "cli.ask.fields": "  {key}: {value}",
            "cli.rules.created": "Criei {path}",
            "cli.mcp.tools": "{n} tools",
            "cli.empty_pipe.what": "Nada chegou pelo pipe.",
            "cli.empty_pipe.fix": 'Mande o próprio pedido pelo pipe, por exemplo: echo "abre o projeto" | {slug} --json',
            "status.mode": "Modo",
            "status.microphone": "Microfone",
            "status.watch": "Olhar",
            "status.listening": "Ouvindo",
            "status.claude": "Claude",
            "status.mcps": "MCPs",
            "status.reminders": "Lembretes",
            "status.waiting": "Esperando",
            "status.today": "Hoje",
            "status.problems": "Problemas",
            "status.not_built": "ainda não construído",
            "status.failed": "não ligou ({slug} doctor)",
            "status.unknown": "desconhecido",
            "mode.careful": "Cauteloso",
            "mode.balanced": "Equilibrado",
            "mode.auto": "Autônomo",
            "level.ok": "ok",
            "level.warn": "atenção",
            "level.error": "erro",
            "level.off": "desligado",
            "cli.stopped": "Parei.",
            "cli.muted": "Microfone fechado.",
            "cli.unmuted": "Microfone aberto.",
            "cli.quit": "O {name} desligou.",
            "cli.cancelled": "Cancelado.",
            "cli.ask.yes_no": "[s/N]",
            "cli.ask.timeout": "Sem resposta em {seconds} s: contou como não.",
            "cli.request.done": "Feito.",
            "cli.request.failed": "Não deu certo.",
            "duration.h_min": "{h} h {m} min",
            "duration.min": "{m} min",
            "duration.s": "{s} s",
            "doctor.ok": "ok",
            "doctor.service": "Serviço e socket",
            "doctor.fail": "problema",
            "feature.ask": "Pedido por texto",
            "feature.talk": "Pedido por voz",
            "feature.mode": "Os modos de permissão",
            "feature.apps": "A permissão de cada app",
            "feature.log": "O registro das ações",
            "feature.undo": "O desfazer",
            "feature.listen": "Ouvir apps",
            "feature.watch": "O olhar proativo",
            "feature.memory": "A memória",
            "feature.mcp": "Os MCPs",
            "feature.rules": "As regras",
            "feature.setup": "A primeira análise",
            "feature.doctor_report": "O relatório do doctor",
            "feature.hook": "O Claude Code nos terminais",
            "feature.reminders": "Os lembretes",
            "feature.shell": "Comandos e terminais",
            "feature.desktop": "Ler e usar apps",
            "feature.vault": "Login pelo cofre de senhas",
            "feature.secrets": "O filtro de senhas",
            "feature.browser": "O endereço das abas do navegador",
            "feature.capture": "Ouvir apps",
            "feature.recipes": "As receitas",
            "feature.schedule": "Os lembretes",
            "feature.brain": "A ligação com o Claude",
            "feature.stt": "A transcrição dos apps ouvidos",
            "feature.updating": "A atualização",
            "feature.setup_screen": "A primeira análise",
            "feature.apps_screen": "A tela de permissões",
            "feature.memory_screen": "A tela da memória",
        },
    },
)
