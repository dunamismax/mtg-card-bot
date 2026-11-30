from typing import Any

from conftest import make_card as base_card
from mtg_card_bot.embeds import (
    EMBED_TOTAL_LIMIT,
    art_embed,
    card_embed,
    code,
    failure_text,
    help_embed,
    legality_embed,
    prices_embed,
    rulings_embed,
    search_embed,
    text_embed,
    truncate,
    with_warnings,
)
from mtg_card_bot.errors import ErrorType, create_error
from mtg_card_bot.lookup import Resolution
from mtg_card_bot.query import CardRequest
from mtg_card_bot.scryfall import Card, SearchResult


def make_card(**extra: Any) -> Card:
    """Alpha Sol Ring, with any field overridden."""
    return base_card(
        **{
            "id": "id-1",
            "name": "Sol Ring",
            "scryfall_uri": "https://scryfall.com/card/lea/270/sol-ring",
            "set_name": "Limited Edition Alpha",
            "set": "lea",
            "collector_number": "270",
            "rarity": "uncommon",
            "artist": "Mark Tedin",
            "prices": {"usd": "1000"},
            "image_uris": {"small": "small.jpg", "art_crop": "art.jpg"},
            "legalities": {
                "commander": "legal",
                "vintage": "restricted",
                "legacy": "banned",
                "modern": "not_legal",
            },
            **extra,
        }
    )


def test_truncate_and_code_escape() -> None:
    assert truncate("abcdef", 4) == "abc…"
    assert truncate("abc", 4) == "abc"
    assert code("a`b") == "`a'b`"


def test_rulings_embed_respects_discord_size_limit() -> None:
    rulings = [
        {"source": "wotc", "published_at": "2020-01-01", "comment": "x" * 1500}
        for _ in range(20)
    ]

    embed = rulings_embed(make_card(), rulings)

    assert len(embed) <= EMBED_TOTAL_LIMIT
    assert 0 < len(embed.fields) < 20
    assert all(len(str(field.value)) <= 1024 for field in embed.fields)
    assert embed.footer.text is not None
    assert embed.footer.text.startswith(f"Showing {len(embed.fields)} of 20 rulings")


def test_rulings_embed_without_rulings() -> None:
    embed = rulings_embed(make_card(), [])
    assert embed.title == "No Rulings Found"


def test_prices_embed_mentions_cheapest_printing() -> None:
    cheapest = make_card(
        id="id-2",
        set="c21",
        set_name="Commander 2021",
        collector_number="263",
        prices={"usd": "0.99"},
        scryfall_uri="https://scryfall.com/card/c21/263/sol-ring",
    )

    embed = prices_embed(make_card(), cheapest=cheapest)

    fields = {str(f.name): str(f.value) for f in embed.fields}
    assert fields["This printing — Limited Edition Alpha (LEA) #270"] == "$1000.00"
    assert fields["Cheapest paper printing"] == (
        "$0.99 — [Commander 2021 (C21) #263](https://scryfall.com/card/c21/263/sol-ring)"
    )
    assert embed.thumbnail.url == "small.jpg"


def test_prices_embed_when_default_printing_is_cheapest() -> None:
    card = make_card()

    embed = prices_embed(card, cheapest=card)

    fields = {str(f.name): str(f.value) for f in embed.fields}
    assert fields["Cheapest paper printing"] == "This is the cheapest paper printing."


def test_legality_and_art_embeds() -> None:
    legality = legality_embed(make_card())
    fields = {str(f.name): str(f.value) for f in legality.fields}
    assert fields == {
        "Legal": "Commander",
        "Restricted": "Vintage",
        "Banned": "Legacy",
        "Not legal": "Modern",
    }

    art = art_embed(make_card())
    assert art.image.url == "art.jpg"
    assert art.footer.text == "Art by Mark Tedin • Limited Edition Alpha (LEA) #270"


def test_failure_text_variants() -> None:
    missing = create_error(ErrorType.NOT_FOUND, "missing")
    assert (
        failure_text(Resolution(CardRequest("t:dragon", random=True), error=missing))
        == "No cards match `t:dragon`. Try broader filters."
    )
    assert "Check the filters" in failure_text(
        Resolution(CardRequest("bolt e:zzz"), error=missing)
    )
    assert (
        failure_text(
            Resolution(
                CardRequest("lightnin"),
                error=missing,
                suggestions=["Lightning Bolt", "Lightning Helix"],
            )
        )
        == "No card named `lightnin`. Did you mean: "
        "**Lightning Bolt**, **Lightning Helix**?"
    )
    assert "slow down" in failure_text(
        Resolution(CardRequest("bolt"), error=create_error(ErrorType.RATE_LIMIT, "429"))
    )
    assert "took too long" in failure_text(
        Resolution(CardRequest("bolt"), error=TimeoutError())
    )


def test_prices_embed_links_stores_and_references() -> None:
    card = make_card(
        purchase_uris={
            "tcgplayer": "https://tcg.example/sol",
            "cardmarket": "https://mkm.example/sol",
            "cardhoarder": "https://ch.example/sol",
        },
        related_uris={
            "gatherer": "https://gatherer.example/sol",
            "edhrec": "https://edhrec.example/sol",
            "tcgplayer_infinite_articles": "https://ignored.example",
        },
    )

    fields = {str(f.name): str(f.value) for f in prices_embed(card).fields}

    assert fields["Buy"] == (
        "[TCGplayer](https://tcg.example/sol) · [Cardmarket](https://mkm.example/sol)"
        " · [Cardhoarder](https://ch.example/sol)"
    )
    assert fields["More"] == (
        "[EDHREC](https://edhrec.example/sol) · "
        "[Gatherer](https://gatherer.example/sol)"
    )
    assert "Buy" not in {str(f.name) for f in prices_embed(make_card()).fields}


def test_art_embed_links_the_back_face_art() -> None:
    dfc = make_card(
        image_uris={},
        card_faces=[
            {"name": "Front", "image_uris": {"art_crop": "front-art.jpg"}},
            {"name": "Back", "image_uris": {"art_crop": "back-art.jpg"}},
        ],
    )

    embed = art_embed(dfc, note="Closest match")

    assert embed.image.url == "front-art.jpg"
    assert embed.description == "*Closest match*\n[Back face art](back-art.jpg)"


def test_text_embed_for_single_and_double_faced_cards() -> None:
    single = text_embed(make_card(type_line="Artifact", oracle_text="{T}: Add {C}{C}."))
    dfc = text_embed(
        make_card(
            mana_cost="",
            card_faces=[
                {"name": "Front", "mana_cost": "{U}", "type_line": "Creature"},
                {"name": "Back", "type_line": "Creature", "oracle_text": "Flying"},
            ],
        )
    )
    blank = text_embed(make_card(type_line="", oracle_text="", mana_cost=""))

    assert single.description == "**Mana Cost:** {R}\n*Artifact*\n{T}: Add {C}{C}."
    assert (dfc.description or "").startswith("**Front {U}**")
    assert blank.description == "No Oracle text."
    assert single.thumbnail.url == "small.jpg"


def test_card_embed_shows_warnings_and_page_marker() -> None:
    embed = card_embed(
        make_card(),
        query="sol ring foo:bar",
        warnings=["Unknown keyword “foo” was ignored."],
        page=(0, 3),
    )

    assert (embed.description or "").splitlines()[:2] == [
        "*⚠️ Scryfall: Unknown keyword “foo” was ignored.*",
        "*Match 1 of 3*",
    ]


def test_with_warnings_folds_lines_into_the_note() -> None:
    assert with_warnings(None, None) is None
    assert with_warnings("Closest", ["w"]) == "Closest\n⚠️ Scryfall: w"
    embed = legality_embed(make_card(), note=with_warnings(None, ["w"]))
    assert embed.description == "*⚠️ Scryfall: w*"


def test_search_embed_pages_and_footer() -> None:
    result = SearchResult({"total_cards": 500, "warnings": ["Ignored x:y."]})
    result.data = [
        make_card(name=f"Goblin {i}", id=f"g{i}", scryfall_uri="") for i in range(15)
    ]

    first = search_embed("t:goblin", result)
    second = search_embed("t:goblin", result, page=1)

    first_lines = (first.description or "").splitlines()
    assert first_lines[0] == "**1.** Goblin 0 · {R} · Instant · $1000.00"
    assert "*⚠️ Scryfall: Ignored x:y.*" in first_lines
    assert first.footer.text == (
        "1-10 of 500 matches • Page 1 of 2 • Open the title for every match on Scryfall"
    )
    assert (second.description or "").startswith("**11.** Goblin 10")


def test_help_mentions_search_text_and_buttons() -> None:
    fields = {str(f.name): str(f.value) for f in help_embed("!").fields}

    assert "`!search t:goblin c:r`" in fields["Search"]
    assert "`!text name`" in fields["What to show"]
    assert "Buttons" in fields["What to show"]
