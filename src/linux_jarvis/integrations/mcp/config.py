"""mcp.json in Claude Code's format, ``${VAR}`` references, tokens in the keyring, and
reading the servers already in ``~/.claude.json`` (R1; plan 2427-2446).

mcp.json keeps only references: every header value and every env value or argument
that could be a secret becomes ``${VAR}``, and the real value goes to the Ubuntu
keyring (service ``jarvis-mcp``, username ``VAR``). ``resolve`` swaps the references back
when a connection opens. A server turned off keeps its entry with ``"disabled": true``.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from linux_jarvis import brand
from linux_jarvis.errors import JarvisError
from linux_jarvis.i18n import t

from . import strings as _strings  # noqa: F401  (registers the catalog)

KEYRING_SERVICE = f"{brand.SLUG}-mcp"
VAR_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")
TRANSPORTS = ("stdio", "http")

#: Words in an env/header/argument name that mark the value as a secret.
SECRET_WORDS = frozenset(
    (  # noqa: SIM905 - a word list reads better as one string
        "key apikey token secret password passwd pass pwd auth authorization bearer credential credentials "
        "cookie session pat private signature cert dsn conn connection jwt"
    ).split()
)
#: Env names whose words are all here are plain settings (``PLANE_BASE_URL``); any other
#: name is treated as a secret, since the stricter reading wins when in doubt.
PLAIN_WORDS = frozenset(
    (  # noqa: SIM905 - a word list reads better as one string
        "url uri host hostname endpoint base slug workspace team org region port log level debug mode name "
        "path dir home timeout lang locale env version tz format project profile headless browser"
    ).split()
)
PLAIN_HEADERS = frozenset({"accept", "content-type", "user-agent", "mcp-protocol-version"})
AUTH_SCHEMES = ("Bearer ", "Basic ", "Token ", "Bot ")


def words(name: str) -> list[str]:
    """``PLANE_API_KEY`` -> [plane, api, key]; ``apiKey`` -> [api, key]."""
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", name)
    return [w for w in re.split(r"[^A-Za-z0-9]+", spaced.lower()) if w]


def looks_like_token(value: str) -> bool:
    """A long opaque string: no spaces, no path or address, many digits and letters.

    shortcut: a heuristic on shape, not entropy; a short token passed as a plain
    positional argument stays in the file. Evolve with gitleaks-style patterns.
    """
    if len(value) < 24 or " " in value or "/" in value or value.startswith(("~", ".", "-")):
        return False
    digits = sum(c.isdigit() for c in value)
    letters = sum(c.isalpha() for c in value)
    return digits >= 4 and letters >= 4


def secret_name(name: str) -> bool:
    return bool(set(words(name)) & SECRET_WORDS)


def env_is_secret(name: str, value: str, server: str = "") -> bool:
    """Secret unless the name is plainly a setting (its words, minus the server's name, are
    all in PLAIN_WORDS) or the value is a file path, and the value does not look like a token."""
    if secret_name(name) or looks_like_token(value):
        return True
    if value.startswith(("/", "~/")) and "://" not in value:
        return False
    ws = set(words(name)) - set(words(server))
    return not ws or not ws <= PLAIN_WORDS


def var_name(server: str, key: str) -> str:
    prefix = re.sub(r"[^A-Z0-9]+", "_", server.upper()).strip("_") or "MCP"
    k = re.sub(r"[^A-Z0-9]+", "_", key.upper()).strip("_") or "SECRET"
    return k if k.startswith(prefix + "_") else f"{prefix}_{k}"


def kind_of(entry: Mapping[str, Any]) -> str:
    kind = str(entry.get("type") or ("stdio" if "command" in entry else "http" if "url" in entry else "?"))
    return "http" if kind == "streamable-http" else kind


def has_reference(value: str) -> bool:
    return bool(VAR_RE.search(value))


@dataclass
class Externalized:
    entry: dict[str, Any]
    secrets: dict[str, str]  # VAR -> value, to store in the keyring and then drop


def externalize(server: str, entry: Mapping[str, Any]) -> Externalized:
    """Copy of ``entry`` with every secret replaced by ``${VAR}``, plus the secrets."""
    out: dict[str, Any] = json.loads(json.dumps(dict(entry)))
    secrets: dict[str, str] = {}

    def ref(key: str, value: str) -> str:
        var = var_name(server, key)
        n = 2
        while var in secrets and secrets[var] != value:
            var = f"{var_name(server, key)}_{n}"
            n += 1
        secrets[var] = value
        return "${" + var + "}"

    env = out.get("env")
    if isinstance(env, dict):
        for k, v in list(env.items()):
            if isinstance(v, str) and not has_reference(v) and env_is_secret(k, v, server):
                env[k] = ref(k, v)
    headers = out.get("headers")
    if isinstance(headers, dict):
        for k, v in list(headers.items()):
            if not isinstance(v, str) or has_reference(v) or k.lower() in PLAIN_HEADERS:
                continue
            scheme = next((s for s in AUTH_SCHEMES if v.startswith(s)), "")
            key = "API_KEY" if k.lower() == "authorization" else k
            headers[k] = scheme + ref(key, v[len(scheme) :])
    args = out.get("args")
    if isinstance(args, list):
        new: list[Any] = []
        flag = ""
        for a in args:
            if not isinstance(a, str) or has_reference(a):
                new.append(a)
                flag = ""
                continue
            if flag:
                new.append(ref(flag, a))
                flag = ""
                continue
            if a.startswith("-") and "=" in a and secret_name(a.split("=", 1)[0]):
                name, value = a.split("=", 1)
                new.append(f"{name}={ref(name.lstrip('-'), value)}")
            elif a.startswith("-") and secret_name(a):
                new.append(a)
                flag = a.lstrip("-")
            elif looks_like_token(a):
                new.append(ref("ARG", a))
            else:
                new.append(a)
        out["args"] = new
    url = out.get("url")
    if isinstance(url, str) and not has_reference(url):
        out["url"] = _externalize_url(url, ref)
    return Externalized(out, secrets)


def _externalize_url(url: str, ref: Callable[[str, str], str]) -> str:
    parts = urlsplit(url)
    netloc = parts.netloc
    if "@" in netloc:
        userinfo, host = netloc.rsplit("@", 1)
        user, _, password = userinfo.partition(":")
        netloc = f"{user}:{ref('PASSWORD', password)}@{host}" if password else f"{ref('USER', user)}@{host}"
    query = parts.query
    if query:
        pairs = [(k, ref(k, v) if secret_name(k) or looks_like_token(v) else v) for k, v in parse_qsl(query)]
        query = urlencode(pairs, safe="${}")
    return urlunsplit((parts.scheme, netloc, parts.path, query, parts.fragment))


def references(entry: Mapping[str, Any]) -> list[str]:
    found: list[str] = []
    for value in _strings_in(entry):
        found += [m.group(1) for m in VAR_RE.finditer(value) if m.group(1) not in found]
    return found


def _strings_in(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, Mapping):
        return [s for v in value.values() for s in _strings_in(v)]
    if isinstance(value, list):
        return [s for v in value for s in _strings_in(v)]
    return []


class MissingSecret(Exception):
    def __init__(self, var: str) -> None:
        super().__init__(var)
        self.var = var


def resolve(entry: Mapping[str, Any], lookup: Callable[[str], str | None]) -> dict[str, Any]:
    """Copy of ``entry`` with ``${VAR}`` and ``${VAR:-default}`` filled in.
    Raises ``MissingSecret`` when a reference has no value and no default."""

    def fill(value: Any) -> Any:
        if isinstance(value, str):
            return VAR_RE.sub(_one, value)
        if isinstance(value, Mapping):
            return {k: fill(v) for k, v in value.items()}
        if isinstance(value, list):
            return [fill(v) for v in value]
        return value

    def _one(m: re.Match[str]) -> str:
        found = lookup(m.group(1))
        if found is None:
            if m.group(2) is None:
                raise MissingSecret(m.group(1))
            return m.group(2)
        return found

    return fill(dict(entry))


# --------------------------------------------------------------------------- keyring


def keyring_get(var: str) -> str | None:
    """Value of ``${VAR}``: the keyring first, then the daemon's environment. Blocking."""
    import keyring
    import keyring.errors

    try:
        value = keyring.get_password(KEYRING_SERVICE, var)
    except keyring.errors.KeyringError as exc:
        raise keyring_error(exc) from None
    return value if value is not None else os.environ.get(var)


def keyring_set(secrets: Mapping[str, str]) -> None:
    import keyring
    import keyring.errors

    try:
        for var, value in secrets.items():
            keyring.set_password(KEYRING_SERVICE, var, value)
    except keyring.errors.KeyringError as exc:
        raise keyring_error(exc) from None


def keyring_error(exc: Exception) -> JarvisError:
    return JarvisError(
        t("mcp.err.keyring.what", detail=type(exc).__name__), t("mcp.err.keyring.fix"), code="mcp_keyring"
    )


# --------------------------------------------------------------------------- files


def read_json(path: Path) -> dict[str, Any]:
    """``{}`` when the file is missing; a JarvisError with the line when it is broken."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    try:
        data = json.loads(text) if text.strip() else {}
    except json.JSONDecodeError as exc:
        raise JarvisError(
            t("mcp.err.bad_json.what", path=path, detail=f"line {exc.lineno}: {exc.msg}"),
            t("mcp.err.bad_json.fix"),
            code="mcp_bad_json",
        ) from None
    return data if isinstance(data, dict) else {}


def write_json(path: Path, data: Mapping[str, Any]) -> None:
    """Atomic write, mode 0600."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def load_servers(path: Path) -> dict[str, dict[str, Any]]:
    servers = read_json(path).get("mcpServers")
    if not isinstance(servers, dict):
        return {}
    return {str(k): dict(v) for k, v in servers.items() if isinstance(v, dict)}


def save_servers(path: Path, servers: Mapping[str, Mapping[str, Any]]) -> None:
    data = read_json(path)
    data["mcpServers"] = {k: dict(v) for k, v in servers.items()}
    write_json(path, data)


def enabled(entry: Mapping[str, Any]) -> bool:
    return not entry.get("disabled", False)


# --------------------------------------------------------------------------- Claude Code


@dataclass(frozen=True)
class Found:
    name: str
    entry: dict[str, Any]
    source: str  # "" for the user settings, else the project directory


def claude_json_path() -> Path:
    return Path.home() / ".claude.json"


def read_claude_code(path: Path) -> list[Found]:
    """Servers in Claude Code's ``~/.claude.json``: the user's (global) and each project's.

    The same name with the same settings shows once; the same name with different
    settings in a project becomes ``name@project``.
    """
    if not path.exists():
        raise JarvisError(
            t("mcp.err.no_claude_json.what", path=path),
            t("mcp.err.no_claude_json.fix", mcp="~/.config/" + brand.SLUG + "/mcp.json"),
            code="mcp_no_claude_json",
        )
    data = read_json(path)
    found: dict[str, Found] = {}

    def add(servers: Any, source: str) -> None:
        if not isinstance(servers, dict):
            return
        for name, entry in servers.items():
            if not isinstance(entry, dict):
                continue
            key = str(name)
            if key in found and found[key].entry != entry:
                key = f"{name}@{Path(source).name or 'project'}"
            if key not in found:
                found[key] = Found(key, dict(entry), source)

    add(data.get("mcpServers"), "")
    projects = data.get("projects")
    if isinstance(projects, dict):
        for project, settings in projects.items():
            if isinstance(settings, dict):
                add(settings.get("mcpServers"), str(project))
    return list(found.values())


def describe(entry: Mapping[str, Any]) -> tuple[str, str]:
    """(field label key, value) safe to show: the command's name or the address's host,
    never arguments, env, headers or query strings (they may carry tokens)."""
    if kind_of(entry) == "stdio":
        args = [a for a in entry.get("args") or [] if isinstance(a, str) and not a.startswith("-")]
        first = Path(args[0]).name if args and not looks_like_token(args[0]) and not has_reference(args[0]) else ""
        return "mcp.import.field.runs", " ".join(x for x in (Path(str(entry.get("command", "?"))).name, first) if x)
    url = str(entry.get("url", ""))
    host = urlsplit(url).hostname or "?"
    return "mcp.import.field.address", host
