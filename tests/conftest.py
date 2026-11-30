"""Shared test setup: puts ``src`` on the path and builds Scryfall cards."""

import sys
from pathlib import Path
from typing import Any

SRC_DIR = Path(__file__).resolve().parents[1] / "src"

if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from mtg_card_bot.scryfall import Card  # noqa: E402


def card_data(**overrides: Any) -> dict[str, Any]:
    """Scryfall JSON for Alpha Lightning Bolt, with any field overridden."""
    data: dict[str, Any] = {
        "object": "card",
        "id": "lightning-bolt-id",
        "oracle_id": "bolt-oracle",
        "name": "Lightning Bolt",
        "layout": "normal",
        "scryfall_uri": "https://scryfall.com/card/lea/161/lightning-bolt",
        "image_uris": {
            "png": "https://img.example/lightning-bolt.png",
            "normal": "https://img.example/lightning-bolt.jpg",
        },
        "mana_cost": "{R}",
        "type_line": "Instant",
        "oracle_text": "Lightning Bolt deals 3 damage to any target.",
        "set_name": "Limited Edition Alpha",
        "set": "lea",
        "collector_number": "161",
        "rarity": "common",
        "artist": "Christopher Rush",
        "prices": {"usd": "1.25", "usd_foil": "3.40"},
        "legalities": {"modern": "legal", "commander": "legal", "standard": "banned"},
    }
    data.update(overrides)
    return data


def make_card(**overrides: Any) -> Card:
    """A :class:`Card` for Alpha Lightning Bolt, with any field overridden."""
    return Card(card_data(**overrides))
