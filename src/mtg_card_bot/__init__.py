"""MTG Card Bot - A Discord bot for Magic: The Gathering card lookups."""

import tomllib
from importlib import metadata
from pathlib import Path

_DISTRIBUTION = "mtg-card-bot"


def _read_version() -> str:
    """The project version, read from the one place it is written down.

    A source checkout (including the VM's releases, which import ``src``
    directly without installing the project) reads ``pyproject.toml``; an
    installed wheel reads its package metadata.
    """
    pyproject = Path(__file__).resolve().parents[2] / "pyproject.toml"
    try:
        project = tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"]
        if project.get("name") == _DISTRIBUTION:
            return str(project["version"])
    except (OSError, KeyError, TypeError, tomllib.TOMLDecodeError):
        pass
    try:
        return metadata.version(_DISTRIBUTION)
    except metadata.PackageNotFoundError:
        return "0.0.0+unknown"


__version__ = _read_version()
