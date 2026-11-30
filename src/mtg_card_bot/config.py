"""Configuration management for the MTG Card Discord bot."""

import math
import os
from pathlib import Path

TRUE_WORDS = frozenset({"true", "1", "yes", "on"})
FALSE_WORDS = frozenset({"false", "0", "no", "off"})


def _raw(key: str) -> str | None:
    """The variable's value, or None when it is unset or blank."""
    value = os.getenv(key)
    if value is None or not value.strip():
        return None
    return value.strip()


def get_bool(key: str, default: bool = False) -> bool:
    """Get a boolean environment variable, failing fast on unknown words."""
    value = _raw(key)
    if value is None:
        return default
    lowered = value.lower()
    if lowered in TRUE_WORDS:
        return True
    if lowered in FALSE_WORDS:
        return False
    raise ValueError(f"{key} must be true or false, got {value!r}")


def get_int(key: str, default: int = 0) -> int:
    """Get an integer environment variable, failing fast on malformed values."""
    value = _raw(key)
    if value is None:
        return default
    try:
        return int(value)
    except ValueError:
        raise ValueError(f"{key} must be a whole number, got {value!r}") from None


def get_float(key: str, default: float = 0.0) -> float:
    """Get a number environment variable, failing fast on malformed values."""
    value = _raw(key)
    if value is None:
        return default
    try:
        number = float(value)
    except ValueError:
        raise ValueError(f"{key} must be a number, got {value!r}") from None
    if not math.isfinite(number):
        raise ValueError(f"{key} must be a finite number, got {value!r}")
    return number


def load_env_file(env_file: Path) -> None:
    """Load variables from a .env file without overriding the environment.

    A variable already present in the environment wins, even when it is set
    to an empty string (``MTG_COMMAND_PREFIX=`` disables prefix commands).
    """
    if not env_file.exists():
        return

    with open(env_file, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line == "" or line.startswith("#"):
                continue

            if "=" in line:
                key, value = line.split("=", 1)
                key = key.strip()
                value = value.strip()

                # Remove quotes if present
                if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                    value = value[1:-1]

                if key not in os.environ:
                    os.environ[key] = value


class MTGConfig:
    """Configuration for MTG Card bot.

    Malformed values raise ValueError here, so a bad deployment fails at
    startup instead of silently running with defaults.
    """

    def __init__(self) -> None:
        self.discord_token = os.getenv("MTG_DISCORD_TOKEN", "")
        self.command_prefix = os.getenv("MTG_COMMAND_PREFIX", "!")
        self.log_level = os.getenv(
            "MTG_LOG_LEVEL", os.getenv("LOG_LEVEL", "info")
        ).lower()
        self.json_logging = get_bool(
            "MTG_JSON_LOGGING", get_bool("JSON_LOGGING", False)
        )
        # Sustained rate: one lookup per cooldown seconds, with short bursts
        # of up to command_burst lookups allowed.
        self.command_cooldown = get_float("MTG_COMMAND_COOLDOWN", 2.0)
        self.command_burst = get_int("MTG_COMMAND_BURST", 3)
        # Scryfall refreshes card data and prices once a day.
        self.cache_ttl = get_float("MTG_CACHE_TTL", 6 * 60 * 60)
        self.sync_commands = get_bool("MTG_SYNC_COMMANDS", True)
        # Sync slash commands to this one server instantly (for testing).
        self.dev_guild_id: int | None = get_int("MTG_DEV_GUILD_ID", 0) or None

    def validate_config(self) -> None:
        """Validate the configuration after loading."""
        if not self.discord_token:
            raise ValueError("MTG_DISCORD_TOKEN is required")

        if self.command_cooldown < 0:
            raise ValueError("MTG_COMMAND_COOLDOWN must be zero or positive")

        if self.command_burst < 1:
            raise ValueError("MTG_COMMAND_BURST must be at least 1")

        if self.cache_ttl < 0:
            raise ValueError("MTG_CACHE_TTL must be zero or positive")

        if self.dev_guild_id is not None and self.dev_guild_id < 0:
            raise ValueError("MTG_DEV_GUILD_ID must be a Discord server ID")

        valid_levels = {"debug", "info", "warn", "warning", "error"}
        if self.log_level not in valid_levels:
            raise ValueError(
                f"Invalid log level: {self.log_level}. Must be one of {valid_levels}"
            )


def load_config() -> MTGConfig:
    """Load configuration for MTG Card bot."""
    return MTGConfig()
