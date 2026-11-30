from pathlib import Path

import pytest

import mtg_card_bot
from mtg_card_bot.config import MTGConfig, load_env_file


def test_load_env_file_and_config_defaults(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for key in [
        "MTG_DISCORD_TOKEN",
        "MTG_COMMAND_PREFIX",
        "MTG_LOG_LEVEL",
        "MTG_JSON_LOGGING",
        "MTG_COMMAND_COOLDOWN",
    ]:
        monkeypatch.delenv(key, raising=False)

    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join(
            [
                'MTG_DISCORD_TOKEN="test-token"',
                "MTG_COMMAND_PREFIX=?",
                "MTG_LOG_LEVEL=WARNING",
                "MTG_JSON_LOGGING=true",
                "MTG_COMMAND_COOLDOWN=3.5",
            ]
        ),
        encoding="utf-8",
    )

    load_env_file(env_file)
    cfg = MTGConfig()

    assert cfg.discord_token == "test-token"
    assert cfg.command_prefix == "?"
    assert cfg.log_level == "warning"
    assert cfg.json_logging is True
    assert cfg.command_cooldown == 3.5

    cfg.validate_config()


def test_validate_config_rejects_invalid_log_level(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MTG_DISCORD_TOKEN", "test-token")
    monkeypatch.setenv("MTG_LOG_LEVEL", "loud")

    cfg = MTGConfig()

    with pytest.raises(ValueError, match="Invalid log level"):
        cfg.validate_config()


def test_config_rejects_invalid_rate_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MTG_DISCORD_TOKEN", "test-token")
    monkeypatch.setenv("MTG_COMMAND_BURST", "0")

    with pytest.raises(ValueError, match="MTG_COMMAND_BURST"):
        MTGConfig().validate_config()


def test_config_new_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ("MTG_COMMAND_BURST", "MTG_CACHE_TTL", "MTG_SYNC_COMMANDS"):
        monkeypatch.delenv(key, raising=False)

    cfg = MTGConfig()

    assert cfg.command_burst == 3
    assert cfg.cache_ttl == 21600
    assert cfg.sync_commands is True


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("MTG_COMMAND_COOLDOWN", "two"),
        ("MTG_COMMAND_BURST", "3.5"),
        ("MTG_CACHE_TTL", "6h"),
        ("MTG_CACHE_TTL", "inf"),
        ("MTG_SYNC_COMMANDS", "ture"),
    ],
)
def test_malformed_values_fail_fast(
    monkeypatch: pytest.MonkeyPatch, key: str, value: str
) -> None:
    monkeypatch.setenv(key, value)

    with pytest.raises(ValueError, match=key):
        MTGConfig()


def test_blank_numbers_use_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MTG_COMMAND_BURST", " ")
    monkeypatch.setenv("MTG_SYNC_COMMANDS", "")

    cfg = MTGConfig()

    assert cfg.command_burst == 3
    assert cfg.sync_commands is True


def test_env_file_respects_explicitly_empty_variables(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("MTG_COMMAND_PREFIX", "")
    monkeypatch.delenv("MTG_LOG_LEVEL", raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text("MTG_COMMAND_PREFIX=!\nMTG_LOG_LEVEL='debug'\n", "utf-8")

    load_env_file(env_file)
    cfg = MTGConfig()
    monkeypatch.delenv("MTG_LOG_LEVEL")

    assert cfg.command_prefix == ""
    assert cfg.log_level == "debug"


def test_version_matches_pyproject() -> None:
    import tomllib

    pyproject = Path(__file__).resolve().parents[1] / "pyproject.toml"
    expected = tomllib.loads(pyproject.read_text("utf-8"))["project"]["version"]
    assert mtg_card_bot.__version__ == expected


def test_dev_guild_id(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MTG_DISCORD_TOKEN", "test-token")
    monkeypatch.delenv("MTG_DEV_GUILD_ID", raising=False)
    assert MTGConfig().dev_guild_id is None

    monkeypatch.setenv("MTG_DEV_GUILD_ID", "123456789012345678")
    assert MTGConfig().dev_guild_id == 123456789012345678

    monkeypatch.setenv("MTG_DEV_GUILD_ID", "-5")
    with pytest.raises(ValueError, match="MTG_DEV_GUILD_ID"):
        MTGConfig().validate_config()

    monkeypatch.setenv("MTG_DEV_GUILD_ID", "my-server")
    with pytest.raises(ValueError, match="MTG_DEV_GUILD_ID"):
        MTGConfig()
