"""Strings of the watcher, in English and Brazilian Portuguese. Owner: watch."""

from __future__ import annotations

from linux_jarvis.i18n import register, t

register(
    "watch",
    {
        "en": {
            "watch.button.yes": "Yes, please",
            "watch.button.not_now": "Not now",
            "watch.button.never": "Don't suggest this",
            "watch.row.every": "every {interval}; last look {ago} ago",
            "watch.row.every_none": "every {interval}; no look yet",
            "watch.row.spaced": "every {interval} (Claude quota at {percent}%); last look {ago} ago",
            "watch.row.paused": "paused: Claude quota at {percent}%; looks again {when}",
            "watch.row.off": "off",
            "watch.row.no_lock": "every {interval}; not looking: the screen lock state is unknown (see {slug} doctor)",
            "watch.set": "Looking every {interval}.",
            "watch.off": "Stopped looking. Turn it back on with: {slug} watch 1m",
            "watch.bad_interval": "'{value}' is not an interval; use 30s, 1m, 5m or off (from 10 s to 1 h).",
            "watch.for.download": "I'll let you know when the download finishes.",
            "watch.for.download_off": "I can't tell when a download finishes: {why}.",
            "watch.for.download_off.fix": "Check the Downloads folder line in: {slug} doctor",
            "watch.downloads.not_running": "the Downloads folder is not being watched",
            "watch.download.title": "Download finished",
            "watch.download.done": "{file} is ready.",
            "watch.quota.paused": "I stopped looking at the screen: Claude quota is at {percent}%. Back {when}.",
            "watch.quota.spaced": "Claude quota is at {percent}%, so I look at the screen only every 5 min.",
            "watch.when.unknown": "when the quota resets",
            "watch.when.at": "at {time}",
            "watch.doctor.notifications": "Notifications of allowed apps",
            "watch.doctor.notifications.off": "Without it, {name} does not notice notifications from your apps.",
            "watch.doctor.downloads": "Downloads folder",
            "watch.doctor.downloads.off": "Without it, {name} cannot tell you when a download finishes.",
            "watch.doctor.typing": "Typing detection",
            "watch.doctor.typing.off": "Without it, an offer may appear while you type.",
            "watch.doctor.lock": "Screen lock state",
            "watch.doctor.lock.off": "Without it, {name} does not look at the screen (it cannot tell if it is locked).",
            "watch.doctor.fix_restart": "Restart {name}: systemctl --user restart {slug}",
        },
        "pt": {
            "watch.button.yes": "Quero",
            "watch.button.not_now": "Agora não",
            "watch.button.never": "Não sugerir isso",
            "watch.row.every": "a cada {interval}; o último foi há {ago}",
            "watch.row.every_none": "a cada {interval}; ainda não olhou",
            "watch.row.spaced": "a cada {interval} (cota do Claude em {percent}%); o último foi há {ago}",
            "watch.row.paused": "pausado: cota do Claude em {percent}%; volta a olhar {when}",
            "watch.row.off": "desligado",
            "watch.row.no_lock": "a cada {interval}; sem olhar: não sei se a tela está bloqueada (veja {slug} doctor)",
            "watch.set": "Olhando a cada {interval}.",
            "watch.off": "Parei de olhar. Para voltar: {slug} watch 1m",
            "watch.bad_interval": "'{value}' não é um intervalo; use 30s, 1m, 5m ou off (de 10 s a 1 h).",
            "watch.for.download": "Aviso quando o download terminar.",
            "watch.for.download_off": "Não consigo saber quando um download termina: {why}.",
            "watch.for.download_off.fix": "Veja a linha da pasta de downloads em: {slug} doctor",
            "watch.downloads.not_running": "a pasta de downloads não está sendo observada",
            "watch.download.title": "Download concluído",
            "watch.download.done": "{file} está pronto.",
            "watch.quota.paused": "Parei de olhar a tela: a cota do Claude está em {percent}%. Volto a olhar {when}.",
            "watch.quota.spaced": "A cota do Claude está em {percent}%, então só olho a tela a cada 5 min.",
            "watch.when.unknown": "quando a cota renovar",
            "watch.when.at": "às {time}",
            "watch.doctor.notifications": "Notificações dos apps liberados",
            "watch.doctor.notifications.off": "Sem isso, o {name} não percebe as notificações dos seus apps.",
            "watch.doctor.downloads": "Pasta de downloads",
            "watch.doctor.downloads.off": "Sem isso, o {name} não avisa quando um download termina.",
            "watch.doctor.typing": "Detecção de digitação",
            "watch.doctor.typing.off": "Sem isso, uma sugestão pode aparecer enquanto você digita.",
            "watch.doctor.lock": "Estado da tela bloqueada",
            "watch.doctor.lock.off": "Sem isso, o {name} não olha a tela (não sabe quando ela está bloqueada).",
            "watch.doctor.fix_restart": "Reinicie o {name}: systemctl --user restart {slug}",
        },
    },
)


def interval_text(seconds: float) -> str:
    """60 -> "1 min", 30 -> "30 s", 90 -> "90 s"."""
    s = int(seconds)
    if s >= 60 and s % 60 == 0:
        return t("duration.min", m=s // 60)
    return t("duration.s", s=s)


def ago_text(seconds: float) -> str:
    s = max(0, int(seconds))
    if s >= 3600:
        return t("duration.h_min", h=s // 3600, m=(s % 3600) // 60)
    if s >= 60:
        return t("duration.min", m=s // 60)
    return t("duration.s", s=s)


def config_value(seconds: float | None) -> str:
    """Seconds -> the config.toml form ("30s", "1m", "off")."""
    if seconds is None:
        return "off"
    s = int(seconds)
    return f"{s // 60}m" if s >= 60 and s % 60 == 0 else f"{s}s"
