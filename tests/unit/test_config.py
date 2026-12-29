from __future__ import annotations

import stat
from pathlib import Path

import pytest

from linux_jarvis import config, errors


def test_every_option_has_the_plans_default(tmp_path: Path) -> None:
    cfg = config.Config.load(tmp_path / "missing.toml")
    expected = {
        "language": "auto",
        "voice.portuguese": "pt-BR-AntonioNeural",
        "voice.english": "en-GB-RyanNeural",
        "voice.follow_up_seconds": 8,
        "voice.quiet_hours": "22:00-07:30",
        "voice.keep_model_loaded": True,
        "voice.microphone": "auto",
        "keys.talk": "<Super>j",
        "keys.stop": "<Super><Shift>j",
        "watch.interval": "1m",
        "watch.offer_every": "10m",
        "claude.default": "sonnet",
        "claude.quick": "haiku",
        "claude.deep": "opus",
        "privacy.keep_conversations_days": 30,
        "privacy.keep_audio": False,
    }
    assert {k: cfg.get(k) for k in expected} == expected
    assert cfg.section("voice")["english"] == "en-GB-RyanNeural"


def test_file_values_override_defaults_and_sections_merge(tmp_path: Path) -> None:
    f = tmp_path / "config.toml"
    f.write_text('[watch]\ninterval = "5m"\n')
    cfg = config.Config.load(f)
    assert cfg.get("watch.interval") == "5m"
    assert cfg.get("watch.offer_every") == "10m"
    assert cfg.section("watch") == {"interval": "5m", "offer_every": "10m"}


def test_save_keeps_comments_and_writes_private_file(tmp_path: Path) -> None:
    f = tmp_path / "config.toml"
    f.write_text('# my comment\nlanguage = "pt"  # keep me\n\n[watch]\ninterval = "1m"  # mine\n')
    cfg = config.Config.load(f)
    cfg.set("watch.interval", "5m")
    cfg.set("privacy.keep_audio", True)
    cfg.save()
    text = f.read_text()
    assert "# my comment" in text and "# keep me" in text and "# mine" in text
    assert 'interval = "5m"' in text and "keep_audio = true" in text
    assert stat.S_IMODE(f.stat().st_mode) == 0o600
    assert config.Config.load(f).get("watch.interval") == "5m"


def test_first_save_creates_the_commented_default_file(tmp_path: Path) -> None:
    f = tmp_path / "config.toml"
    cfg = config.Config.load(f)
    cfg.set("language", "en")
    cfg.save()
    text = f.read_text()
    assert "# false frees about 0.9 GB" in text and 'language = "en"' in text


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("language", "fr"),
        ("voice.follow_up_seconds", "8"),
        ("voice.keep_model_loaded", 1),
        ("watch.interval", "soon"),
        ("watch.offer_every", "off"),
        ("voice.quiet_hours", "late"),
    ],
)
def test_bad_values_are_refused(tmp_path: Path, key: str, value: object) -> None:
    cfg = config.Config.load(tmp_path / "c.toml")
    with pytest.raises(ValueError):
        cfg.set(key, value)


def test_broken_file_says_what_and_how_to_fix(tmp_path: Path) -> None:
    f = tmp_path / "config.toml"
    f.write_text("language = \n")
    with pytest.raises(errors.JarvisError) as info:
        config.Config.load(f)
    assert info.value.code == "config_invalid"
    assert info.value.what and str(f) in info.value.fix


def test_unknown_keys_are_kept_and_ignored(tmp_path: Path) -> None:
    f = tmp_path / "config.toml"
    f.write_text('future_option = 1\n[voice]\nnew_thing = "x"\n')
    cfg = config.Config.load(f)
    assert cfg.get("voice.english") == "en-GB-RyanNeural"


def test_parse_duration() -> None:
    assert config.parse_duration("30s") == 30
    assert config.parse_duration("1m") == 60
    assert config.parse_duration("5min") == 300
    assert config.parse_duration("1h") == 3600
    assert config.parse_duration("off") is None
    with pytest.raises(ValueError):
        config.parse_duration("1 week")


def test_morning_summary_has_a_default(tmp_path: Path) -> None:
    assert config.Config.load(tmp_path / "missing.toml").get("schedule.morning_summary") == "off"
