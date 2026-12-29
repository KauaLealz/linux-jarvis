from __future__ import annotations

import json
import stat
from pathlib import Path

import pytest

from linux_jarvis.errors import JarvisError
from linux_jarvis.integrations.mcp import config


def test_plan_example_keeps_settings_and_moves_tokens() -> None:
    plane = {
        "command": "uvx",
        "args": ["plane-mcp-server", "stdio"],
        "env": {
            "PLANE_BASE_URL": "https://plane.example.com",
            "PLANE_WORKSPACE_SLUG": "my-team",
            "PLANE_API_KEY": "plane_api_0123456789abcdef",
        },
    }
    ext = config.externalize("plane", plane)
    assert ext.entry["env"] == {
        "PLANE_BASE_URL": "https://plane.example.com",
        "PLANE_WORKSPACE_SLUG": "my-team",
        "PLANE_API_KEY": "${PLANE_API_KEY}",
    }
    assert ext.secrets == {"PLANE_API_KEY": "plane_api_0123456789abcdef"}
    assert ext.entry["args"] == ["plane-mcp-server", "stdio"]
    assert plane["env"]["PLANE_API_KEY"] == "plane_api_0123456789abcdef"  # input untouched

    outline = {"type": "http", "url": "https://outline.example.com/mcp", "headers": {"Authorization": "Bearer abc"}}
    ext = config.externalize("outline", outline)
    assert ext.entry["headers"] == {"Authorization": "Bearer ${OUTLINE_API_KEY}"}
    assert ext.secrets == {"OUTLINE_API_KEY": "abc"}


def test_unknown_env_names_tokens_in_args_and_urls_are_secrets() -> None:
    entry = {
        "command": "npx",
        "args": ["-y", "server", "--api-key", "k1", "--token=t2", "ghp_0123456789abcdefghijklmnop", "/home/x/y"],
        "env": {"FOO": "bar", "DEBUG": "1", "LOG_LEVEL": "info", "SERVER_URL": "https://u:pw@db.example.com"},
        "url": "https://h.example.com/mcp?apiKey=zzz&lang=pt",
    }
    ext = config.externalize("srv", entry)
    flat = json.dumps(ext.entry)
    for secret in ("k1", "t2", "ghp_0123456789abcdefghijklmnop", "zzz", "pw@", '"bar"'):
        assert secret not in flat, secret
    assert ext.entry["env"]["DEBUG"] == "1" and ext.entry["env"]["LOG_LEVEL"] == "info"
    assert ext.entry["env"]["FOO"] == "${SRV_FOO}"
    assert ext.entry["args"][:4] == ["-y", "server", "--api-key", "${SRV_API_KEY}"]
    assert "/home/x/y" in ext.entry["args"] and "lang=pt" in ext.entry["url"]
    # Everything removed can be put back.
    assert config.resolve(ext.entry, ext.secrets.get) == {
        **entry,
        "url": "https://h.example.com/mcp?apiKey=zzz&lang=pt",
    }


def test_references_already_present_stay() -> None:
    ext = config.externalize("p", {"command": "x", "env": {"P_KEY": "${P_KEY}"}, "headers": {"X-Key": "${X}"}})
    assert ext.secrets == {} and ext.entry["env"] == {"P_KEY": "${P_KEY}"}


def test_resolve_defaults_and_missing() -> None:
    entry = {"url": "https://${HOST:-x.example.com}/mcp", "headers": {"A": "Bearer ${TOK}"}}
    assert config.resolve(entry, {"TOK": "s"}.get)["headers"]["A"] == "Bearer s"
    assert config.resolve(entry, {"TOK": "s"}.get)["url"] == "https://x.example.com/mcp"
    assert config.references(entry) == ["HOST", "TOK"]
    with pytest.raises(config.MissingSecret) as exc:
        config.resolve(entry, {}.get)
    assert exc.value.var == "TOK"


def test_keyring_round_trip(fake_keyring, monkeypatch: pytest.MonkeyPatch) -> None:
    config.keyring_set({"A_TOKEN": "v"})
    assert fake_keyring.store == {(config.KEYRING_SERVICE, "A_TOKEN"): "v"}
    assert config.keyring_get("A_TOKEN") == "v"
    monkeypatch.setenv("B_TOKEN", "from-env")
    assert config.keyring_get("B_TOKEN") == "from-env"
    assert config.keyring_get("C_TOKEN") is None


def test_read_claude_code_global_and_projects(tmp_path: Path) -> None:
    path = tmp_path / ".claude.json"
    path.write_text(
        json.dumps(
            {
                "mcpServers": {"Context7": {"type": "http", "url": "https://mcp.context7.com/mcp"}},
                "projects": {
                    "/home/u/a": {"mcpServers": {"Context7": {"type": "http", "url": "https://mcp.context7.com/mcp"}}},
                    "/home/u/shop": {"mcpServers": {"Context7": {"command": "other"}, "stripe": {"command": "npx"}}},
                    "/home/u/b": {"mcpServers": {}},
                },
            }
        )
    )
    found = config.read_claude_code(path)
    assert [(f.name, f.source) for f in found] == [
        ("Context7", ""),
        ("Context7@shop", "/home/u/shop"),
        ("stripe", "/home/u/shop"),
    ]


def test_read_claude_code_errors(tmp_path: Path) -> None:
    with pytest.raises(JarvisError) as exc:
        config.read_claude_code(tmp_path / "missing.json")
    assert exc.value.code == "mcp_no_claude_json" and exc.value.fix
    bad = tmp_path / "bad.json"
    bad.write_text('{"mcpServers": {,}}')
    with pytest.raises(JarvisError) as exc:
        config.read_claude_code(bad)
    assert "line 1" in exc.value.what and exc.value.fix


def test_describe_never_shows_secrets() -> None:
    assert config.describe({"command": "/usr/bin/uvx", "args": ["--from", "plane-mcp-server", "stdio"]}) == (
        "mcp.import.field.runs",
        "uvx plane-mcp-server",
    )
    assert config.describe({"command": "npx", "args": ["ghp_0123456789abcdefghijklmnop"]})[1] == "npx"
    assert config.describe({"type": "http", "url": "https://u:p@h.example.com/mcp?token=x"})[1] == "h.example.com"


def test_save_is_private_and_keeps_other_keys(tmp_path: Path) -> None:
    path = tmp_path / "mcp.json"
    path.write_text(json.dumps({"other": 1, "mcpServers": {}}))
    config.save_servers(path, {"a": {"command": "x"}})
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert json.loads(path.read_text()) == {"other": 1, "mcpServers": {"a": {"command": "x"}}}
    assert config.load_servers(path) == {"a": {"command": "x"}}


def test_docs_example_has_only_references() -> None:
    example = Path(__file__).resolve().parents[3] / "docs" / "examples" / "mcp.json"
    servers = config.load_servers(example)
    assert set(servers) == {"plane", "outline", "context7", "old-server"}
    assert not config.enabled(servers["old-server"])
    for name, entry in servers.items():
        assert config.externalize(name, entry).secrets == {}, name
