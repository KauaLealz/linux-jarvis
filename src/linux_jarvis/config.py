"""config.toml: load, read, change and save without losing the user's comments.

Every option has a default (plan lines 2521-2556), so the file may not exist. The
defaults are the commented file below; a new file is created from it on the first save.

    cfg = Config.load(paths.config_file)
    cfg.get("voice.portuguese")          # "pt-BR-AntonioNeural"
    cfg.set("watch.interval", "5m")      # validated against the default's type
    cfg.save()                           # atomic, keeps comments and order

apps.toml (permissions) belongs to policy, mcp.json to integrations.mcp: not here.
Owner: foundation (K02). Shared contract.
"""

from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path
from typing import Any

import tomlkit
from tomlkit.exceptions import TOMLKitError
from tomlkit.toml_document import TOMLDocument

from linux_jarvis import errors

DEFAULT_TOML = """\
language = "auto"                          # auto, pt or en

[voice]
portuguese = "pt-BR-AntonioNeural"
english = "en-GB-RyanNeural"
follow_up_seconds = 8
quiet_hours = "22:00-07:30"
keep_model_loaded = true                   # false frees about 0.9 GB
microphone = "auto"                        # never opens a Bluetooth headset

[keys]
talk = "<Super>j"
stop = "<Super><Shift>j"

[watch]
interval = "1m"
offer_every = "10m"

[claude]
default = "sonnet"
quick = "haiku"
deep = "opus"

[privacy]
keep_conversations_days = 30
keep_audio = false

[schedule]
morning_summary = "off"                    # "08:00" sends the morning summary every day
"""

#: Allowed values for options that are a closed list.
CHOICES: dict[str, tuple[str, ...]] = {
    "language": ("auto", "pt", "en"),
}

#: Options whose value is a duration ("30s", "1m", "5m", "off" where allowed).
DURATIONS: dict[str, bool] = {  # key -> "off" allowed
    "watch.interval": True,
    "watch.offer_every": False,
}

_DURATION = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(min|s|m|h)?\s*$")
_QUIET = re.compile(r"^([01]\d|2[0-3]):[0-5]\d-([01]\d|2[0-3]):[0-5]\d$")


def parse_duration(text: str) -> float | None:
    """'30s' -> 30.0, '1m' -> 60.0, '1h' -> 3600.0, 'off' -> None. Raises ValueError."""
    if text.strip().lower() == "off":
        return None
    m = _DURATION.match(text)
    if not m:
        raise ValueError(f"not a duration: {text!r} (use 30s, 1m, 5m or 1h)")
    value, unit = float(m.group(1)), (m.group(2) or "s")
    return value * {"s": 1, "m": 60, "min": 60, "h": 3600}[unit]


def _plain(value: Any) -> Any:
    return value.unwrap() if hasattr(value, "unwrap") else value


DEFAULTS: dict[str, Any] = _plain(tomlkit.parse(DEFAULT_TOML))


def _default(key: str) -> Any:
    node: Any = DEFAULTS
    for part in key.split("."):
        if not isinstance(node, dict) or part not in node:
            raise KeyError(key)
        node = node[part]
    return node


def validate(key: str, value: Any) -> Any:
    """Check ``value`` for ``key``. Returns the value (ints accepted for floats). Raises ValueError."""
    default = _default(key)
    if isinstance(default, dict):
        raise ValueError(f"{key} is a section, not an option")
    if isinstance(default, bool):
        if not isinstance(value, bool):
            raise ValueError(f"{key} must be true or false")
    elif isinstance(default, int):
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f"{key} must be a whole number")
    elif isinstance(default, str) and not isinstance(value, str):
        raise ValueError(f"{key} must be text")
    if key in CHOICES and value not in CHOICES[key]:
        raise ValueError(f"{key} must be one of {', '.join(CHOICES[key])}")
    if key in DURATIONS:
        seconds = parse_duration(str(value))
        if seconds is None and not DURATIONS[key]:
            raise ValueError(f"{key} cannot be off")
    if key == "voice.quiet_hours" and value and not _QUIET.match(str(value)):
        raise ValueError("voice.quiet_hours must look like 22:00-07:30")
    return value


class Config:
    """The loaded config.toml plus defaults."""

    def __init__(self, path: Path, document: TOMLDocument | None = None) -> None:
        self.path = path
        self._doc = document  # None: file does not exist yet

    @classmethod
    def load(cls, path: Path) -> Config:
        try:
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return cls(path, None)
        try:
            doc = tomlkit.parse(text)
        except TOMLKitError as exc:
            raise errors.config_invalid(str(exc), path) from exc
        cfg = cls(path, doc)
        for key in cfg._user_keys():
            try:
                validate(key, cfg._user_value(key))
            except KeyError:
                continue  # unknown keys are kept and ignored (a newer version may know them)
            except ValueError as exc:
                raise errors.config_invalid(str(exc), path) from exc
        return cfg

    def _user_keys(self) -> list[str]:
        out: list[str] = []

        def walk(prefix: str, node: Any) -> None:
            for k, v in node.items():
                full = f"{prefix}{k}"
                if isinstance(v, dict):
                    walk(f"{full}.", v)
                else:
                    out.append(full)

        if self._doc is not None:
            walk("", self._doc)
        return out

    def _user_value(self, key: str) -> Any:
        node: Any = self._doc
        for part in key.split("."):
            if node is None or part not in node:
                raise KeyError(key)
            node = node[part]
        return _plain(node)

    def get(self, key: str) -> Any:
        """Value of a dotted key ("voice.portuguese"); the default when the file does not set it."""
        default = _default(key)
        try:
            value = self._user_value(key)
        except (KeyError, TypeError):
            return default
        if isinstance(default, dict):
            return {**default, **(value if isinstance(value, dict) else {})}
        return value

    def section(self, name: str) -> dict[str, Any]:
        value = self.get(name)
        if not isinstance(value, dict):
            raise KeyError(f"{name} is an option, not a section")
        return value

    def set(self, key: str, value: Any) -> None:
        """Change one option in memory. Call ``save()`` to write it."""
        validate(key, value)
        if self._doc is None:
            self._doc = tomlkit.parse(DEFAULT_TOML)
        *sections, leaf = key.split(".")
        node: Any = self._doc
        for part in sections:
            if part not in node:
                node[part] = tomlkit.table()
            node = node[part]
        node[leaf] = value

    def save(self) -> None:
        """Write atomically (mode 0600), keeping comments and order."""
        if self._doc is None:
            self._doc = tomlkit.parse(DEFAULT_TOML)
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".config.", suffix=".toml")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(tomlkit.dumps(self._doc))
            os.chmod(tmp, 0o600)
            os.replace(tmp, self.path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise


def load(path: Path | None = None) -> Config:
    """Load config.toml from the standard location (or ``path``)."""
    if path is None:
        from linux_jarvis import paths

        path = paths.resolve().config_file
    return Config.load(path)
