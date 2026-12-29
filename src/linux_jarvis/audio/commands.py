"""Direct commands: a fixed list, compared by sound, checked before calling Claude (V6).

Plan 2165-2198. Phrases of two words or more hit 74 of 90 in the research, and none of
48 common sentences became a command; single words hit 26 of 54, so almost the whole
list uses phrases. Single words ("para", "stop") count only while Jarvis is speaking
and someone talks over him (barge-in, plan 2153).

Commands that change the system go through ``tools.call("run", ...)`` (wpctl,
playerctl, loginctl), never a shell of our own: the import boundary and the permission
engine stay in the path. They finish within 1 s without Claude.
"""

from __future__ import annotations

import datetime as dt
import re
import shutil
from dataclasses import dataclass
from enum import StrEnum

from linux_jarvis.audio import phonetic

THRESHOLD = 84.0
#: "olha a cada N": the same limits as ``jarvis watch`` (watch's MIN_INTERVAL/MAX_INTERVAL).
#: Outside them the phrase changes nothing: a misheard "1 segundo" must not start a look
#: every second (each look costs Claude quota) and stay saved in the config.
WATCH_MIN, WATCH_MAX = 10, 3600


class Do(StrEnum):
    STOP = "stop"
    RESUME = "resume"
    VOLUME_DOWN = "volume_down"
    VOLUME_UP = "volume_up"
    VOLUME_SET = "volume_set"
    MEDIA_PAUSE = "media_pause"
    MEDIA_NEXT = "media_next"
    LOCK = "lock"
    MUTE = "mute"
    LISTEN_OFF = "listen_off"
    WATCH_OFF = "watch_off"
    MODE_CAREFUL = "mode_careful"
    MODE_BALANCED = "mode_balanced"
    MODE_AUTO = "mode_auto"
    WATCH_EVERY = "watch_every"
    OFFER_YES = "offer_yes"
    OFFER_NOT_NOW = "offer_not_now"
    OFFER_NEVER = "offer_never"
    ANSWER_YES = "answer_yes"
    ANSWER_NO = "answer_no"
    TIME = "time"
    DATE = "date"
    APP_BLOCK = "app_block"
    APP_ON_REQUEST = "app_on_request"
    APP_ALLOW = "app_allow"


#: Commands allowed while the screen is locked: only sound ones (plan 2572-2574).
SOUND: frozenset[Do] = frozenset(
    {Do.STOP, Do.RESUME, Do.VOLUME_DOWN, Do.VOLUME_UP, Do.VOLUME_SET, Do.MEDIA_PAUSE, Do.MEDIA_NEXT, Do.MUTE}
)

PHRASES: dict[Do, tuple[str, ...]] = {
    Do.STOP: (
        "para tudo",
        "pode parar",
        "cancela",
        "cancela isso",
        "stop everything",
        "stop it",
        "cancel",
        "cancel that",
    ),
    Do.RESUME: ("continua", "pode continuar", "continue", "go on", "keep going"),
    Do.VOLUME_DOWN: (
        "abaixa o volume",
        "baixa o volume",
        "diminui o volume",
        "volume down",
        "turn the volume down",
        "turn it down",
        "lower the volume",
    ),
    Do.VOLUME_UP: (
        "aumenta o volume",
        "sobe o volume",
        "volume up",
        "turn the volume up",
        "turn it up",
        "raise the volume",
    ),
    Do.MEDIA_PAUSE: ("pausa a música", "pausa a musica", "para a música", "pause the music", "pause music"),
    Do.MEDIA_NEXT: ("próxima música", "pula a música", "next song", "next track", "skip the song"),
    Do.LOCK: ("trava a tela", "bloqueia a tela", "lock the screen", "lock screen"),
    Do.MUTE: ("fica mudo", "fica muda", "go mute", "mute yourself"),
    Do.LISTEN_OFF: ("para de ouvir", "stop listening"),
    Do.WATCH_OFF: ("para de olhar", "stop watching", "stop looking"),
    Do.MODE_CAREFUL: ("modo cauteloso", "careful mode"),
    Do.MODE_BALANCED: ("modo equilibrado", "balanced mode"),
    Do.MODE_AUTO: ("modo automático", "modo autônomo", "auto mode", "automatic mode", "autonomous mode"),
    Do.TIME: ("que horas são", "que hora é", "what time is it"),
    Do.OFFER_NOT_NOW: ("agora não", "agora nao", "not now", "maybe later"),
    Do.OFFER_NEVER: ("não sugere isso", "nunca mais sugere isso", "don't suggest that", "never suggest that"),
    Do.DATE: ("que dia é hoje", "qual é a data de hoje", "what day is it", "what's the date today"),
}

MODES: frozenset[Do] = frozenset({Do.MODE_CAREFUL, Do.MODE_BALANCED, Do.MODE_AUTO})
#: One app's or site's permission (plan 245, 330, 385). The value is the apps.toml one.
PERMISSION: dict[Do, str] = {Do.APP_BLOCK: "blocked", Do.APP_ON_REQUEST: "on_request", Do.APP_ALLOW: "allowed"}
#: ``Match.name`` for "este site" / "este app": the active window's site or app.
HERE_SITE, HERE_APP = "@site", "@app"

#: Answers to an open offer from watch (requests/watch.md): only while an offer is open.
OFFER: frozenset[Do] = frozenset({Do.OFFER_YES, Do.OFFER_NOT_NOW, Do.OFFER_NEVER})
OFFER_SINGLE: dict[Do, tuple[str, ...]] = {
    Do.OFFER_YES: ("pode", "quero", "sim", "pode sim", "quero sim", "yes", "sure", "go ahead"),
    Do.OFFER_NOT_NOW: ("depois", "later"),
    Do.OFFER_NEVER: ("nunca", "never"),
}

#: Answers to a question of a voice request (plan 553-554): only while one is open.
QUESTION: frozenset[Do] = frozenset({Do.ANSWER_YES, Do.ANSWER_NO})
QUESTION_FORMS: dict[Do, tuple[str, ...]] = {
    Do.ANSWER_YES: ("sim", "pode", "pode sim", "sim pode", "claro", "pode fazer", "yes", "sure", "go ahead", "do it"),
    Do.ANSWER_NO: ("não", "nao", "não pode", "melhor não", "agora não", "no", "don't", "no thanks"),
}

#: One-word forms, accepted only when someone talks over Jarvis.
SINGLE: dict[Do, tuple[str, ...]] = {
    Do.STOP: ("para", "pare", "chega", "cancela", "stop", "cancel", "enough"),
    Do.RESUME: ("continua", "continue"),
}

_WAKE = re.compile(r"^\s*(?:(?:hey|ei|ey|oi|olá|ok)\s*[,!.]?\s+)?(?:d?j[ae]rv[ie]s|jarbas|harvis)\s*[,!.:]*\s*", re.I)

_NUMBERS = {
    "zero": 0, "dez": 10, "vinte": 20, "trinta": 30, "quarenta": 40, "cinquenta": 50, "sessenta": 60,
    "setenta": 70, "oitenta": 80, "noventa": 90, "cem": 100, "ten": 10, "twenty": 20, "thirty": 30,
    "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90, "hundred": 100,
    "metade": 50, "half": 50,
}  # fmt: skip
_SMALL = {"um": 1, "uma": 1, "dois": 2, "duas": 2, "tres": 3, "cinco": 5, "one": 1, "two": 2, "three": 3, "five": 5}
_WATCH_EVERY = re.compile(
    r"^(?:olha|olhe|look)\s+(?:a\s+cada|every)\s+(\d{1,3}|\w+)\s+(minutos?|segundos?|minutes?|seconds?)$"
)
_MODE_WORDS = {
    Do.MODE_CAREFUL: ("cauteloso", "careful"),
    Do.MODE_BALANCED: ("equilibrado", "balanced"),
    Do.MODE_AUTO: ("automatico", "autonomo", "auto", "automatic", "autonomous"),
}
_MODE_FOR = re.compile(r"^(?:modo\s+(\w+)|(\w+)\s+mode)\s+(?:por|durante|for)\s+(.+)$")
_DURATION = re.compile(r"^(?:(\d{1,3}|\w+)\s+)?(horas?|hours?|minutos?|minutes?)(\s+(?:e|and)\s+(?:meia|a\s+half))?$")
_HALF_HOUR = re.compile(r"^(?:meia\s+hora|half\s+an\s+hour)$")
_ART = r"(?:(?:o|a|os|as|the)\s+)?"
_ASK_ONLY = r"(?:so\s+quando\s+eu\s+pedir|only\s+when\s+i\s+ask)"
_PERMISSION_FORMS: tuple[tuple[Do, re.Pattern[str]], ...] = (
    (Do.APP_BLOCK, re.compile(r"^nunca\s+(?:olhe|olha|leia|le)\s+(?:este|esse|nesse|neste)\s+(site)$")),
    (Do.APP_BLOCK, re.compile(r"^never\s+(?:look\s+at|read)\s+this\s+(site)$")),
    (Do.APP_BLOCK, re.compile(rf"^(?:bloqueia|bloqueie|bloquear|block)\s+{_ART}(.+)$")),
    (Do.APP_ALLOW, re.compile(rf"^(?:libera|libere|liberar|desbloqueia|desbloqueie|allow|unblock)\s+{_ART}(.+)$")),
    (Do.APP_ON_REQUEST, re.compile(rf"^{_ASK_ONLY}\s+(?:(?:para|pra|pro|for)\s+)?{_ART}(.+)$")),
    (Do.APP_ON_REQUEST, re.compile(rf"^{_ART}(.+?)\s+{_ASK_ONLY}$")),
)
_HERE = {
    "este site": HERE_SITE, "esse site": HERE_SITE, "site": HERE_SITE, "this site": HERE_SITE,
    "este app": HERE_APP, "esse app": HERE_APP, "este aplicativo": HERE_APP, "esse aplicativo": HERE_APP,
    "this app": HERE_APP,
}  # fmt: skip
_NOT_APPS = frozenset({"tela", "screen", "the screen", "isso", "isto", "that", "this", "it"})
#: Longer objects are sentences for Claude ("bloqueia o número da Ana no WhatsApp").
APP_WORDS = 3
_VOLUME_SET = re.compile(
    r"^(?:o\s+)?volume\s+(?:em|no|na|a|pra|para|to|at)?\s*(\d{1,3}|\w+)(?:\s*(?:%|por\s*cento|percent))?$"
)


@dataclass(frozen=True)
class Match:
    do: Do
    score: float
    text: str  # what was heard, without the name
    value: int | None = None  # volume level; seconds for "olha a cada" and a timed mode
    name: str = ""  # the app or site said (APP_*), or HERE_SITE / HERE_APP


def strip_wake(text: str) -> str:
    return _WAKE.sub("", text, count=1).strip()


def match(
    text: str, *, single: bool = False, offer: bool = False, question: bool = False, threshold: float = THRESHOLD
) -> Match | None:
    """The command ``text`` asks for, or None. ``single`` allows one-word forms (barge-in);
    ``offer`` allows the answers to an open offer ("pode", "agora não"); ``question`` the
    answers to an open question ("sim", "não"), which win over the offer's."""
    heard = strip_wake(text)
    plain = phonetic.plain(heard)
    if not plain:
        return None
    w = _WATCH_EVERY.match(plain)
    if w:
        raw = w.group(1)
        n = int(raw) if raw.isdigit() else _NUMBERS.get(raw) or _SMALL.get(raw)
        if n:
            return Match(Do.WATCH_EVERY, 100.0, heard, n * (60 if w.group(2).startswith("min") else 1))
    m = _VOLUME_SET.match(plain)
    if m:
        raw = m.group(1)
        value = int(raw) if raw.isdigit() else _NUMBERS.get(raw)
        if value is not None and 0 <= value <= 100:
            return Match(Do.VOLUME_SET, 100.0, heard, value)
    timed = _timed_mode(plain, heard)
    if timed is not None:
        return timed
    words = len(plain.split())
    best: Match | None = None
    extra: dict[Do, tuple[str, ...]] = {}
    offer = offer and not question
    for allowed, forms in ((single, SINGLE), (offer, OFFER_SINGLE), (question, QUESTION_FORMS)):
        if allowed:
            for do, words_ in forms.items():
                extra[do] = extra.get(do, ()) + words_
    table = {do: PHRASES.get(do, ()) + extra.get(do, ()) for do in set(PHRASES) | set(extra)}
    if not offer:
        table = {do: ph for do, ph in table.items() if do not in OFFER}
    for do, phrases in table.items():
        for phrase in phrases:
            n = len(phonetic.plain(phrase).split())
            if abs(n - words) > 1 or (n == 1 and words != 1):
                continue
            score = phonetic.similarity(plain, phrase)
            if score >= threshold and (best is None or score > best.score):
                best = Match(do, score, heard)
    return best or _permission(plain, heard)


def _timed_mode(plain: str, heard: str) -> Match | None:
    """ "modo autônomo por uma hora" (plan 378): the mode and its length in seconds."""
    m = _MODE_FOR.match(plain)
    if not m:
        return None
    word = m.group(1) or m.group(2)
    do = next((d for d, names in _MODE_WORDS.items() if word in names), None)
    if do is None:
        scored = [(phonetic.similarity(word, n), d) for d, names in _MODE_WORDS.items() for n in names]
        score, do = max(scored, key=lambda x: x[0])
        if score < THRESHOLD:
            return None
    seconds = duration(m.group(3))
    return Match(do, 100.0, heard, seconds) if seconds else None


def duration(plain: str) -> int | None:
    """Seconds in "uma hora", "30 minutos", "duas horas e meia", "half an hour"; None if unclear."""
    plain = plain.strip()
    if _HALF_HOUR.match(plain):
        return 1800
    m = _DURATION.match(plain)
    if not m:
        return None
    raw = m.group(1)
    if raw is None or raw in ("a", "an"):
        n = 1
    else:
        n = int(raw) if raw.isdigit() else _NUMBERS.get(raw) or _SMALL.get(raw) or 0
    unit = 3600 if m.group(2).startswith(("hora", "hour")) else 60
    total = n * unit + (unit // 2 if m.group(3) else 0)
    return total or None


def _permission(plain: str, heard: str) -> Match | None:
    """ "bloqueia o WhatsApp", "libera o Slack", "o Discord só quando eu pedir", "nunca olhe
    este site". The name is resolved against apps.toml by the voice service."""
    for do, pattern in _PERMISSION_FORMS:
        m = pattern.match(plain)
        if not m:
            continue
        name = m.group(1).strip()
        if name in _NOT_APPS or len(name.split()) > APP_WORDS:
            return None
        return Match(do, 100.0, heard, name=_HERE.get(name, name))
    return None


#: Parts of an app id or host that name no app ("org.gnome.Nautilus", "web.whatsapp.com").
_GENERIC = frozenset({
    "org", "com", "net", "io", "br", "www", "web", "app", "desktop", "github", "gitlab", "gnome", "kde",
    "freedesktop", "flatpak", "mail", "m",
})  # fmt: skip


def resolve_app(
    name: str, apps: list[str], sites: list[str], *, threshold: float = THRESHOLD
) -> list[tuple[str, bool]]:
    """The apps.toml keys ``name`` sounds like, as (key, is_site). All keys tied at the best
    score come back ("WhatsApp": the app and web.whatsapp.com); [] when nothing is close.

    shortcut: compares with the keys only (desktop ids and hosts), not the apps' display
    names, so "Arquivos" does not find org.gnome.Nautilus. Pass display names in when
    policy exposes them."""
    spoken = phonetic.plain(name)
    forms = {spoken, spoken.replace(" ", "")}
    scored: list[tuple[float, str, bool]] = []
    for key, site in [(k, False) for k in apps] + [(k, True) for k in sites]:
        parts = [p for p in re.split(r"[.\-_ ]+", key.lower()) if p and p not in _GENERIC]
        keys = {phonetic.plain(key), *parts, " ".join(parts), "".join(parts)}
        score = max(phonetic.similarity(f, k) for f in forms for k in keys if k)
        if score >= threshold:
            scored.append((score, key, site))
    top = max((sc for sc, _, _ in scored), default=0.0)
    return [(key, site) for sc, key, site in scored if sc == top]


# --------------------------------------------------------------------------- commands to run

SINK = "@DEFAULT_AUDIO_SINK@"
STEP = "10%"


def run_commands(m: Match, *, playerctl: bool | None = None, players: list[str] | None = None) -> list[str]:
    """The command lines for ``tools.call("run")`` (one simple command each), or [] when the
    command is not a system one. ``players``: MPRIS bus names, used only without playerctl."""
    if playerctl is None:
        playerctl = shutil.which("playerctl") is not None
    if m.do is Do.VOLUME_DOWN:
        return [f"wpctl set-volume {SINK} {STEP}-"]
    if m.do is Do.VOLUME_UP:
        return [f"wpctl set-volume -l 1.0 {SINK} {STEP}+"]
    if m.do is Do.VOLUME_SET and m.value is not None:
        return [f"wpctl set-volume {SINK} {m.value / 100:.2f}"]
    if m.do in (Do.MEDIA_PAUSE, Do.MEDIA_NEXT):
        verb = "pause" if m.do is Do.MEDIA_PAUSE else "next"
        if playerctl:
            return [f"playerctl --all-players {verb}"]
        # shortcut: without playerctl, one busctl call per MPRIS player (policy allows only one
        # simple command per line, and busctl is not on its locked-screen list). Remove once the
        # installer guarantees playerctl.
        method = "Pause" if verb == "pause" else "Next"
        return [
            f"busctl --user call {p} /org/mpris/MediaPlayer2 org.mpris.MediaPlayer2.Player {method}"
            for p in players or []
            if re.fullmatch(r"org\.mpris\.MediaPlayer2\.[A-Za-z0-9_.\-]+", p)
        ]
    if m.do is Do.LOCK:
        return ["loginctl lock-session"]
    return []


async def mpris_players() -> list[str]:
    """Bus names of the media players on the session bus (read-only ListNames)."""
    from dbus_fast import BusType, Message
    from dbus_fast.aio import MessageBus

    bus = await MessageBus(bus_type=BusType.SESSION).connect()
    try:
        reply = await bus.call(
            Message(
                destination="org.freedesktop.DBus",
                path="/org/freedesktop/DBus",
                interface="org.freedesktop.DBus",
                member="ListNames",
            )
        )
        names = reply.body[0] if reply is not None and reply.body else []
        return sorted(n for n in names if n.startswith("org.mpris.MediaPlayer2."))
    finally:
        bus.disconnect()


_WEEKDAYS = {
    "pt": ("segunda-feira", "terça-feira", "quarta-feira", "quinta-feira", "sexta-feira", "sábado", "domingo"),
    "en": ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"),
}
_MONTHS = {
    "pt": ("janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho", "agosto", "setembro", "outubro",
           "novembro", "dezembro"),
    "en": ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
           "November", "December"),
}  # fmt: skip


def say_time(now: dt.datetime, language: str) -> str:
    if language == "pt":
        if now.minute == 0:
            return f"São {now.hour} horas." if now.hour != 1 else "É uma hora."
        return f"São {now.hour}h{now.minute:02d}."
    hour = now.hour % 12 or 12
    return f"It's {hour}:{now.minute:02d} {'AM' if now.hour < 12 else 'PM'}."


def say_date(now: dt.datetime, language: str) -> str:
    wd = _WEEKDAYS[language][now.weekday()]
    month = _MONTHS[language][now.month - 1]
    if language == "pt":
        return f"Hoje é {wd}, {now.day} de {month}."
    return f"Today is {wd}, {month} {now.day}."


def say_watch_range(language: str) -> str:
    """The answer when "olha a cada N" is outside watch's limits: what happened + how to fix."""
    if language == "pt":
        return (
            "Só consigo olhar a cada 10 segundos até 60 minutos, então mantive o intervalo. "
            "Diga, por exemplo: olha a cada 5 minutos."
        )
    return (
        "I can look every 10 seconds up to 60 minutes, so I kept the interval. Say, for example: look every 5 minutes."
    )
