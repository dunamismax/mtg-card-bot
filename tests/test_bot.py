# These tests check internal helpers directly.
# pyright: reportPrivateUsage=false
import asyncio
import datetime
import io
from collections.abc import AsyncIterator
from typing import Any, cast
from unittest.mock import AsyncMock

import discord
import pytest
import pytest_asyncio

from conftest import make_card
from mtg_card_bot import embeds as embed_builders
from mtg_card_bot.bot import MTGCardBot, Reply, fit_reply
from mtg_card_bot.config import MTGConfig
from mtg_card_bot.errors import ErrorType, create_error
from mtg_card_bot.lookup import Resolution
from mtg_card_bot.query import CardRequest, LookupMode
from mtg_card_bot.scryfall import Card


class FakeChannel:
    def __init__(self) -> None:
        self.sent_messages: list[dict[str, Any]] = []

    async def send(self, **kwargs: Any) -> None:
        self.sent_messages.append(kwargs)


class FakeAuthor:
    def __init__(
        self, user_id: int = 1, name: str = "Stephen", *, bot: bool = False
    ) -> None:
        self.id = user_id
        self.name = name
        self.bot = bot


class FakeMessage:
    def __init__(
        self,
        content: str,
        *,
        message_id: int = 1,
        author: FakeAuthor | None = None,
        channel: FakeChannel | None = None,
        age_seconds: float = 0,
    ) -> None:
        self.content = content
        self.id = message_id
        self.author = author or FakeAuthor()
        self.channel = channel or FakeChannel()
        self.created_at = discord.utils.utcnow() - datetime.timedelta(
            seconds=age_seconds
        )
        self.reactions: list[str] = []

    def to_reference(self, *, fail_if_not_exists: bool = True) -> str:
        assert fail_if_not_exists is False
        return f"reference-{self.id}"

    async def add_reaction(self, emoji: str) -> None:
        self.reactions.append(emoji)


@pytest_asyncio.fixture
async def bot(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[MTGCardBot]:
    monkeypatch.setenv("MTG_DISCORD_TOKEN", "test-token")
    for key in ("MTG_COMMAND_COOLDOWN", "MTG_COMMAND_BURST", "MTG_COMMAND_PREFIX"):
        monkeypatch.delenv(key, raising=False)
    instance = MTGCardBot(MTGConfig())
    yield instance
    await instance.close()


def stub_resolver(
    bot: MTGCardBot,
    monkeypatch: pytest.MonkeyPatch,
    cards: dict[str, Card],
    notes: dict[str, str] | None = None,
) -> list[list[CardRequest]]:
    """Resolve requests from a name -> card table; returns the recorded batches."""
    batches: list[list[CardRequest]] = []
    notes = notes or {}

    async def resolve_many(requests: list[CardRequest]) -> list[Resolution]:
        batches.append(list(requests))
        results: list[Resolution] = []
        for request in requests:
            key = request.query.casefold()
            if key in cards:
                results.append(Resolution(request, cards[key], notes.get(key)))
            else:
                results.append(
                    Resolution(
                        request,
                        error=create_error(ErrorType.NOT_FOUND, "missing"),
                        suggestions=["Lightning Bolt"] if key == "lightnin" else [],
                    )
                )
        return results

    monkeypatch.setattr(bot.resolver, "resolve_many", resolve_many)
    return batches


def field_map(embed: discord.Embed) -> dict[str, str]:
    return {str(field.name): str(field.value) for field in embed.fields}


async def send(bot: MTGCardBot, text: str, **kwargs: Any) -> FakeMessage:
    message = FakeMessage(text, **kwargs)
    await bot.on_message(cast(Any, message))
    return message


# -- parsing ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "requests"),
    [
        ("!lightning bolt", [CardRequest("lightning bolt")]),
        ("!rules counterspell", [CardRequest("counterspell", LookupMode.RULINGS)]),
        ("!price sol ring", [CardRequest("sol ring", LookupMode.PRICES)]),
        ("!price of progress", [CardRequest("price of progress")]),
        ("!legal sol ring", [CardRequest("sol ring", LookupMode.LEGALITY)]),
        ("!art bolt", [CardRequest("bolt", LookupMode.ART)]),
        (
            "!rand rarity:mythic e:mh3",
            [CardRequest("rarity:mythic e:mh3", random=True)],
        ),
        (
            "!bolt; counterspell; r",
            [
                CardRequest("bolt"),
                CardRequest("counterspell"),
                CardRequest("", random=True),
            ],
        ),
        (
            "Look: [[Sol Ring|LEA]] and [[?Bolt]]",
            [
                CardRequest("Sol Ring", set_code="lea"),
                CardRequest("Bolt", LookupMode.RULINGS),
            ],
        ),
    ],
)
def test_plan_message(bot: MTGCardBot, text: str, requests: list[CardRequest]) -> None:
    plan = bot._plan_message(text)
    assert plan is not None
    assert plan.requests == requests


@pytest.mark.parametrize("text", ["hello there", "!!!", "!", "! ", "!!bolt", ""])
def test_plan_message_ignores_chatter(bot: MTGCardBot, text: str) -> None:
    assert bot._plan_message(text) is None


def test_plan_message_help_and_usage(bot: MTGCardBot) -> None:
    help_plan = bot._plan_message("!help")
    usage_plan = bot._plan_message("!rules")
    assert help_plan is not None and help_plan.help
    assert usage_plan is not None and usage_plan.usage_error


def test_plan_message_caps_card_count(bot: MTGCardBot) -> None:
    plan = bot._plan_message("!" + "; ".join(f"card {i}" for i in range(15)))
    assert plan is not None
    assert len(plan.requests) == 10
    assert plan.truncated


# -- rate limiting and duplicates -------------------------------------------


def test_token_bucket_allows_bursts_then_throttles(bot: MTGCardBot) -> None:
    bot.config.command_cooldown = 2.0
    bot.config.command_burst = 3

    assert [bot._allow_user(7, now=100.0) for _ in range(4)] == [
        True,
        True,
        True,
        False,
    ]
    assert bot._allow_user(7, now=102.0) is True  # one token refilled
    assert bot._allow_user(8, now=102.0) is True  # other users unaffected


async def test_rate_limited_user_gets_a_reaction_not_silence(
    bot: MTGCardBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_resolver(bot, monkeypatch, {f"card {i}": make_card() for i in range(5)})
    bot.config.command_burst = 1

    first = await send(bot, "!card 1", message_id=1)
    second = await send(bot, "!card 2", message_id=2)

    assert len(first.channel.sent_messages) == 1
    assert second.channel.sent_messages == []
    assert second.reactions == ["⏳"]


async def test_duplicate_messages_are_suppressed(
    bot: MTGCardBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    batches = stub_resolver(bot, monkeypatch, {"bolt": make_card()})
    channel = FakeChannel()

    await send(bot, "!bolt", message_id=1, channel=channel)
    await send(bot, "!bolt", message_id=1, channel=channel)  # redelivered
    await send(bot, "!BOLT ", message_id=2, channel=channel)  # double-send

    assert len(batches) == 1
    assert len(channel.sent_messages) == 1


async def test_bot_messages_are_ignored(
    bot: MTGCardBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    batches = stub_resolver(bot, monkeypatch, {})
    await send(bot, "[[Bolt]]", author=FakeAuthor(bot=True))
    assert batches == []


# -- single card replies ------------------------------------------------------


async def test_bracket_lookup_replies_with_card_embed(
    bot: MTGCardBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    card = make_card()
    stub_resolver(bot, monkeypatch, {"lightning bolt": card})

    message = await send(bot, "Could you grab [[Lightning Bolt]] for me?")

    sent = message.channel.sent_messages
    assert len(sent) == 1
    assert sent[0]["reference"] == "reference-1"
    assert sent[0]["mention_author"] is False
    embed = sent[0]["embeds"][0]
    assert embed.title == "Lightning Bolt"
    assert embed.url == card.scryfall_uri
    assert embed.description == "**Mana Cost:** {R} · **Price:** $1.25 · $3.40 foil"
    assert embed.image.url == "https://img.example/lightning-bolt.png"
    fields = field_map(embed)
    assert fields["Legal in"] == "Modern, Commander"
    assert fields["Banned in"] == "Standard"
    assert embed.footer.text == (
        "Limited Edition Alpha (LEA) #161 • Common • Art by Christopher Rush"
    )


async def test_closest_match_note_is_shown(
    bot: MTGCardBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_resolver(
        bot,
        monkeypatch,
        {"bolt": make_card()},
        notes={"bolt": "`bolt` matches 41 cards — showing the most played"},
    )

    message = await send(bot, "!bolt")

    embed = message.channel.sent_messages[0]["embeds"][0]
    assert (embed.description or "").startswith(
        "*`bolt` matches 41 cards — showing the most played*"
    )


async def test_filtered_result_is_labelled(
    bot: MTGCardBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_resolver(bot, monkeypatch, {"bolt e:2xm": make_card(rarity="rare")})

    message = await send(bot, "!bolt e:2xm")

    embed = message.channel.sent_messages[0]["embeds"][0]
    assert (embed.description or "").startswith("*Filtered result for: `bolt e:2xm`*")
    assert embed.color == discord.Colour(0xFFD700)


async def test_card_without_image_shows_rules_text(
    bot: MTGCardBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_resolver(bot, monkeypatch, {"bolt": make_card(image_uris={})})

    message = await send(bot, "!bolt")

    embed = message.channel.sent_messages[0]["embeds"][0]
    assert "*Instant*\nLightning Bolt deals 3 damage to any target." in (
        embed.description or ""
    )
    assert embed.image.url is None


async def test_double_faced_card_shows_both_faces(
    bot: MTGCardBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    dfc = make_card(
        name="Delver of Secrets // Insectile Aberration",
        image_uris={},
        card_faces=[
            {"name": "Delver of Secrets", "image_uris": {"normal": "front.jpg"}},
            {"name": "Insectile Aberration", "image_uris": {"normal": "back.jpg"}},
        ],
    )
    stub_resolver(bot, monkeypatch, {"delver": dfc})
    compose = AsyncMock(return_value=io.BytesIO(b"jpeg"))
    monkeypatch.setattr("mtg_card_bot.bot.compose_card_faces", compose)

    message = await send(bot, "[[delver]]")

    sent = message.channel.sent_messages[0]
    compose.assert_awaited_once_with(dfc, client=bot.image_client)
    assert sent["files"][0].filename == "card-1.jpg"
    assert sent["embeds"][0].image.url == "attachment://card-1.jpg"


async def test_double_faced_card_links_back_face_when_composition_fails(
    bot: MTGCardBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    dfc = make_card(
        image_uris={},
        card_faces=[
            {"name": "Front", "image_uris": {"png": "front.png"}},
            {"name": "Back", "image_uris": {"png": "back.png"}},
        ],
    )
    stub_resolver(bot, monkeypatch, {"delver": dfc})
    monkeypatch.setattr(
        "mtg_card_bot.bot.compose_card_faces",
        AsyncMock(side_effect=RuntimeError("cdn down")),
    )

    message = await send(bot, "[[delver]]")

    sent = message.channel.sent_messages[0]
    assert "files" not in sent
    embed = sent["embeds"][0]
    assert embed.image.url == "front.png"
    assert "[View back face](back.png)" in (embed.description or "")


async def test_not_found_offers_suggestions(
    bot: MTGCardBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_resolver(bot, monkeypatch, {})

    message = await send(bot, "!lightnin")

    embed = message.channel.sent_messages[0]["embeds"][0]
    assert embed.title == "Error"
    assert embed.description == (
        "No card named `lightnin`. Did you mean: **Lightning Bolt**?"
    )


async def test_comma_separated_names_become_a_multi_lookup(
    bot: MTGCardBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    batches = stub_resolver(
        bot,
        monkeypatch,
        {
            "ore gorger": make_card(name="Ore Gorger"),
            "skyfire kirin": make_card(name="Skyfire Kirin"),
        },
    )
    monkeypatch.setattr(
        "mtg_card_bot.bot.compose_card_grid",
        AsyncMock(return_value=io.BytesIO(b"jpeg")),
    )

    message = await send(bot, "!Ore Gorger,Skyfire Kirin")

    assert len(batches) == 2
    embed = message.channel.sent_messages[0]["embeds"][0]
    assert "Ore Gorger" in (embed.description or "")
    assert "Skyfire Kirin" in (embed.description or "")


# -- multi-card replies ---------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "grid_available"),
    [
        ("!bolt; counterspell; nope", True),
        ("Compare [[Bolt]] with [[Counterspell]] and [[nope]].", True),
        ("Compare [[Bolt]] with [[Counterspell]] and [[nope]].", False),
    ],
)
async def test_multi_card_sends_grid(
    bot: MTGCardBot, monkeypatch: pytest.MonkeyPatch, text: str, grid_available: bool
) -> None:
    bolt = make_card()
    counterspell = make_card(
        name="Counterspell",
        scryfall_uri="https://scryfall.com/card/7ed/counterspell",
        prices={"usd": "2.50"},
    )
    stub_resolver(
        bot,
        monkeypatch,
        {"bolt": bolt, "counterspell": counterspell},
        notes={"counterspell": "Closest match"},
    )
    compose = AsyncMock(
        return_value=io.BytesIO(b"jpeg"),
        side_effect=None if grid_available else RuntimeError("No card images"),
    )
    monkeypatch.setattr("mtg_card_bot.bot.compose_card_grid", compose)

    message = await send(bot, text)

    compose.assert_awaited_once_with([bolt, counterspell], client=bot.image_client)
    sent = message.channel.sent_messages
    assert len(sent) == 1
    embeds = sent[0]["embeds"]
    assert len(embeds) == 1
    description = embeds[0].description or ""
    assert "[Lightning Bolt](https://scryfall.com/card/lea/161/lightning-bolt)" in (
        description
    )
    assert "Counterspell" in description
    assert "closest match" in description.lower()
    assert "$2.50" in description
    assert "No card named `nope`" in description

    if grid_available:
        assert sent[0]["files"][0].filename == "cards.jpg"
        assert embeds[0].image.url == "attachment://cards.jpg"
    else:
        assert "files" not in sent[0]
        assert embeds[0].image.url is None


async def test_mixed_modes_send_one_message_with_several_embeds(
    bot: MTGCardBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    bolt = make_card()
    stub_resolver(
        bot, monkeypatch, {"bolt": bolt, "sol ring": make_card(name="Sol Ring")}
    )
    rulings = AsyncMock(
        return_value=[
            {"source": "wotc", "published_at": "2024-01-01", "comment": "Yes."}
        ]
    )
    monkeypatch.setattr(bot.scryfall_client, "get_card_rulings", rulings)
    monkeypatch.setattr(bot.resolver, "cheapest_printing", AsyncMock(return_value=None))

    message = await send(bot, "[[bolt]] [[?bolt]] [[$sol ring]] [[#sol ring]]")

    embeds = message.channel.sent_messages[0]["embeds"]
    assert [embed.title for embed in embeds] == [
        "Lightning Bolt",
        "Rulings for Lightning Bolt",
        "Sol Ring",
        "Sol Ring",
    ]
    assert field_map(embeds[1]) == {"Wizards (2024-01-01)": "Yes."}
    assert "This printing — Limited Edition Alpha (LEA) #161" in field_map(embeds[2])
    assert field_map(embeds[3])["Banned"] == "Standard"


async def test_help_command(bot: MTGCardBot) -> None:
    message = await send(bot, "!help")
    embed = message.channel.sent_messages[0]["embeds"][0]
    assert embed.title == "MTG Card Bot"
    assert "[[Sol Ring|LEA]]" in field_map(embed)["Pick a printing"]


# -- message edits ------------------------------------------------------------


async def test_edit_looks_up_only_new_cards(
    bot: MTGCardBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    batches = stub_resolver(bot, monkeypatch, {"bolt": make_card()})
    before = FakeMessage("[[Bolt]] and [[lightnin]]")
    after = FakeMessage("[[Bolt]] and [[lightning bolt]]", channel=before.channel)

    await bot.on_message_edit(cast(Any, before), cast(Any, after))

    assert batches == [[CardRequest("lightning bolt")]]


async def test_edit_ignores_case_only_changes(
    bot: MTGCardBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    batches = stub_resolver(bot, monkeypatch, {"shock": make_card(name="Shock")})
    before = FakeMessage("[[bolt]]")
    after = FakeMessage("[[Bolt]] [[ shock ]]", channel=before.channel)

    await bot.on_message_edit(cast(Any, before), cast(Any, after))

    assert batches == [[CardRequest("shock")]]


async def test_old_or_unchanged_edits_are_ignored(
    bot: MTGCardBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    batches = stub_resolver(bot, monkeypatch, {})
    same = FakeMessage("[[Bolt]]")
    old_before = FakeMessage("[[Bolt]]", age_seconds=3600)
    old_after = FakeMessage("[[Shock]]", age_seconds=3600)

    await bot.on_message_edit(cast(Any, same), cast(Any, same))
    await bot.on_message_edit(cast(Any, old_before), cast(Any, old_after))

    assert batches == []


# -- housekeeping -----------------------------------------------------------------


def test_prune_state_forgets_old_entries(bot: MTGCardBot) -> None:
    bot._recent_commands[(1, "old")] = 0.0
    bot._recent_commands[(1, "new")] = 1000.0
    bot._processed_message_ids[1] = 0.0
    bot._rate_buckets[1] = (0.0, 0.0)

    bot._prune_state(1000.0)

    assert list(bot._recent_commands) == [(1, "new")]
    assert bot._processed_message_ids == {}
    assert bot._rate_buckets == {}


async def test_close_shuts_the_image_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MTG_DISCORD_TOKEN", "test-token")
    instance = MTGCardBot(MTGConfig())

    await instance.close()

    assert instance.image_client.is_closed


def test_slash_commands_are_registered(bot: MTGCardBot) -> None:
    names = {command.name for command in bot.tree.get_commands()}
    assert names == {
        "card",
        "price",
        "rules",
        "legality",
        "art",
        "image",
        "text",
        "random",
        "search",
        "help",
    }


# -- Discord message limits ---------------------------------------------------


def _big_embed(title: str, size: int = 2500) -> discord.Embed:
    return discord.Embed(title=title, description="x" * size)


def test_fit_reply_keeps_combined_embeds_under_discord_limit() -> None:
    reply = Reply([_big_embed(f"Rulings {i}") for i in range(4)])

    fitted = fit_reply(reply)

    assert (
        sum(len(embed) for embed in fitted.embeds) <= embed_builders.EMBED_TOTAL_LIMIT
    )
    assert [embed.title for embed in fitted.embeds] == [
        "Rulings 0",
        "Rulings 1",
        "Error",
    ]
    assert "2 more results did not fit" in (fitted.embeds[-1].description or "")


def test_fit_reply_keeps_truncation_notice_with_ten_results() -> None:
    reply = Reply([discord.Embed(title=f"Card {i}") for i in range(10)])
    notice = embed_builders.error_embed("Only the first 10 cards were looked up.")

    fitted = fit_reply(reply, [notice])

    assert len(fitted.embeds) == 10
    last = fitted.embeds[-1].description or ""
    assert "Only the first 10 cards were looked up." in last
    assert "1 more result did not fit" in last


def test_fit_reply_drops_attachments_of_dropped_embeds() -> None:
    kept = _big_embed("Kept", 5000)
    kept.set_image(url="attachment://card-1.jpg")
    dropped = _big_embed("Dropped", 3000)
    dropped.set_image(url="attachment://card-2.jpg")
    files = [
        discord.File(io.BytesIO(b"1"), filename="card-1.jpg"),
        discord.File(io.BytesIO(b"2"), filename="card-2.jpg"),
    ]

    fitted = fit_reply(Reply([kept, dropped], files))

    assert [file.filename for file in fitted.files] == ["card-1.jpg"]


def test_fit_reply_leaves_small_replies_alone() -> None:
    reply = Reply([discord.Embed(title="Bolt")])
    assert fit_reply(reply).embeds == reply.embeds


async def test_many_rulings_lookups_fit_in_one_message(
    bot: MTGCardBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_resolver(
        bot,
        monkeypatch,
        {name: make_card(name=name.title()) for name in ("bolt", "shock", "opt")},
    )
    rulings = [
        {"source": "wotc", "published_at": "2024-01-01", "comment": "y" * 1000}
        for _ in range(8)
    ]
    monkeypatch.setattr(
        bot.scryfall_client, "get_card_rulings", AsyncMock(return_value=rulings)
    )

    message = await send(bot, "[[?bolt]] [[?shock]] [[?opt]]")

    sent = message.channel.sent_messages[0]["embeds"]
    assert sum(len(embed) for embed in sent) <= embed_builders.EMBED_TOTAL_LIMIT
    assert "did not fit" in (sent[-1].description or "")


async def test_modal_double_faced_card_shows_its_mana_cost(
    bot: MTGCardBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    mdfc = make_card(
        name="Sea Gate Restoration // Sea Gate, Reborn",
        layout="modal_dfc",
        mana_cost="",
        card_faces=[
            {"name": "Sea Gate Restoration", "mana_cost": "{4}{U}{U}{U}"},
            {"name": "Sea Gate, Reborn", "mana_cost": ""},
        ],
    )
    stub_resolver(bot, monkeypatch, {"sea gate": mdfc})

    message = await send(bot, "!sea gate")

    embed = message.channel.sent_messages[0]["embeds"][0]
    assert "**Mana Cost:** {4}{U}{U}{U}" in (embed.description or "")


# -- slash commands -----------------------------------------------------------


class FakeResponse:
    def __init__(self) -> None:
        self.messages: list[dict[str, Any]] = []
        self.deferred: list[dict[str, Any]] = []

    async def send_message(self, content: str | None = None, **kwargs: Any) -> None:
        self.messages.append({"content": content, **kwargs})

    async def defer(self, **kwargs: Any) -> None:
        self.deferred.append(kwargs)


class FakeFollowup:
    def __init__(self, error: Exception | None = None) -> None:
        self.sent: list[dict[str, Any]] = []
        self.error = error

    async def send(self, **kwargs: Any) -> None:
        if self.error is not None:
            raise self.error
        self.sent.append(kwargs)


class FakeInteraction:
    def __init__(self, user_id: int = 1, followup_error: Exception | None = None):
        self.user = FakeAuthor(user_id)
        self.response = FakeResponse()
        self.followup = FakeFollowup(followup_error)


def slash(bot: MTGCardBot, name: str) -> Any:
    command = bot.tree.get_command(name)
    assert isinstance(command, discord.app_commands.Command)
    return command


def record_requests(
    bot: MTGCardBot, monkeypatch: pytest.MonkeyPatch, card: Card | None = None
) -> list[CardRequest]:
    seen: list[CardRequest] = []

    async def build_reply(
        requests: list[CardRequest],
        *,
        truncated: bool = False,
        requester_id: int | None = None,
    ) -> Reply:
        seen.extend(requests)
        return Reply([embed_builders.card_embed(card or make_card())])

    monkeypatch.setattr(bot, "build_reply", build_reply)
    return seen


@pytest.mark.parametrize(
    ("name", "mode"),
    [
        ("card", LookupMode.CARD),
        ("price", LookupMode.PRICES),
        ("rules", LookupMode.RULINGS),
        ("legality", LookupMode.LEGALITY),
        ("art", LookupMode.ART),
    ],
)
async def test_lookup_slash_commands_defer_then_follow_up(
    bot: MTGCardBot, monkeypatch: pytest.MonkeyPatch, name: str, mode: LookupMode
) -> None:
    seen = record_requests(bot, monkeypatch)
    interaction = FakeInteraction()

    await slash(bot, name).callback(interaction, "  Lightning Bolt ", set_code=" LEA ")

    assert seen == [CardRequest("Lightning Bolt", mode, "lea")]
    assert interaction.response.deferred == [{"thinking": True}]
    assert interaction.followup.sent[0]["embeds"][0].title == "Lightning Bolt"


async def test_slash_command_rejects_an_empty_card_name(
    bot: MTGCardBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = record_requests(bot, monkeypatch)
    interaction = FakeInteraction()

    await slash(bot, "card").callback(interaction, "   ", None)

    assert seen == []
    assert interaction.response.messages == [
        {"content": "Please provide a card name.", "ephemeral": True}
    ]


async def test_slash_commands_share_the_user_rate_limit(
    bot: MTGCardBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    record_requests(bot, monkeypatch)
    bot.config.command_burst = 1
    first, second = FakeInteraction(), FakeInteraction()

    await slash(bot, "card").callback(first, "bolt", None)
    await slash(bot, "card").callback(second, "bolt", None)

    assert first.followup.sent
    assert second.response.deferred == []
    assert second.response.messages[0]["ephemeral"] is True
    assert "very quickly" in second.response.messages[0]["content"]


async def test_slash_command_recovers_from_unexpected_errors(
    bot: MTGCardBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(bot, "build_reply", AsyncMock(side_effect=KeyError("boom")))
    interaction = FakeInteraction()

    await slash(bot, "card").callback(interaction, "bolt", None)

    embed = interaction.followup.sent[0]["embeds"][0]
    assert embed.description == "Sorry, something went wrong."


async def test_slash_command_survives_a_failed_followup(
    bot: MTGCardBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    record_requests(bot, monkeypatch)
    response = cast(Any, type("Response", (), {"status": 500, "reason": "boom"})())
    interaction = FakeInteraction(
        followup_error=discord.HTTPException(response, "boom")
    )

    await slash(bot, "card").callback(interaction, "bolt", None)

    assert interaction.response.deferred == [{"thinking": True}]


async def test_random_slash_command(
    bot: MTGCardBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = record_requests(bot, monkeypatch)

    await slash(bot, "random").callback(FakeInteraction(), " t:dragon ")
    await slash(bot, "random").callback(FakeInteraction(user_id=2), None)

    assert seen == [
        CardRequest("t:dragon", random=True),
        CardRequest("", random=True),
    ]


async def test_help_slash_command_is_ephemeral(bot: MTGCardBot) -> None:
    interaction = FakeInteraction()

    await slash(bot, "help").callback(interaction)

    message = interaction.response.messages[0]
    assert message["ephemeral"] is True
    assert message["embed"].title == "MTG Card Bot"


# -- autocomplete -------------------------------------------------------------


def autocomplete(bot: MTGCardBot) -> Any:
    return slash(bot, "card")._params["card"].autocomplete


async def test_autocomplete_clamps_choices_to_discord_limits(
    bot: MTGCardBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    names = ["A" * 120] + [f"Card {i}" for i in range(40)]
    monkeypatch.setattr(
        bot.scryfall_client, "autocomplete", AsyncMock(return_value=names)
    )

    choices = await autocomplete(bot)(FakeInteraction(), "car")

    assert len(choices) == 25
    assert choices[0].name == "A" * 100
    assert choices[0].value == "A" * 100
    assert choices[1].name == "Card 0"


async def test_autocomplete_gives_up_quietly(
    bot: MTGCardBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    import mtg_card_bot.bot as bot_module

    async def slow(partial: str) -> list[str]:
        await asyncio.sleep(1)
        return ["Too Late"]

    monkeypatch.setattr(bot_module, "AUTOCOMPLETE_TIMEOUT", 0.01)
    monkeypatch.setattr(bot.scryfall_client, "autocomplete", slow)
    assert await autocomplete(bot)(FakeInteraction(), "too") == []

    monkeypatch.setattr(
        bot.scryfall_client,
        "autocomplete",
        AsyncMock(side_effect=create_error(ErrorType.RATE_LIMIT, "429")),
    )
    assert await autocomplete(bot)(FakeInteraction(), "too") == []


# -- other lookup modes -------------------------------------------------------


async def test_image_mode_shows_only_the_card_image(
    bot: MTGCardBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_resolver(bot, monkeypatch, {"bolt": make_card()})

    message = await send(bot, "[[!bolt]]")

    embed = message.channel.sent_messages[0]["embeds"][0]
    assert embed.image.url == "https://img.example/lightning-bolt.png"
    assert embed.fields == []


async def test_image_mode_composes_double_faced_cards(
    bot: MTGCardBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    dfc = make_card(
        image_uris={},
        card_faces=[
            {"name": "Front", "image_uris": {"normal": "front.jpg"}},
            {"name": "Back", "image_uris": {"normal": "back.jpg"}},
        ],
    )
    stub_resolver(bot, monkeypatch, {"delver": dfc})
    monkeypatch.setattr(
        "mtg_card_bot.bot.compose_card_faces",
        AsyncMock(return_value=io.BytesIO(b"jpeg")),
    )

    message = await send(bot, "!image delver")

    sent = message.channel.sent_messages[0]
    assert sent["files"][0].filename == "card-2.jpg"
    assert sent["embeds"][0].image.url == "attachment://card-2.jpg"


async def test_art_mode_shows_the_art_crop(
    bot: MTGCardBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    card = make_card(image_uris={"art_crop": "https://img.example/art.jpg"})
    stub_resolver(bot, monkeypatch, {"bolt": card})

    message = await send(bot, "!art bolt")

    embed = message.channel.sent_messages[0]["embeds"][0]
    assert embed.image.url == "https://img.example/art.jpg"
    assert (embed.footer.text or "").startswith("Art by Christopher Rush")


async def test_failed_detail_lookup_becomes_an_error_embed(
    bot: MTGCardBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_resolver(bot, monkeypatch, {"bolt": make_card()})
    monkeypatch.setattr(
        bot.scryfall_client,
        "get_card_rulings",
        AsyncMock(side_effect=create_error(ErrorType.NETWORK, "down")),
    )

    message = await send(bot, "[[?bolt]]")

    embed = message.channel.sent_messages[0]["embeds"][0]
    assert embed.title == "Error"
    assert "Could not reach Scryfall" in (embed.description or "")


async def test_too_many_cards_adds_a_truncation_notice(
    bot: MTGCardBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_resolver(
        bot, monkeypatch, {f"card {i}": make_card(name=f"Card {i}") for i in range(12)}
    )
    monkeypatch.setattr(
        "mtg_card_bot.bot.compose_card_grid",
        AsyncMock(return_value=io.BytesIO(b"jpeg")),
    )

    message = await send(bot, "!" + "; ".join(f"card {i}" for i in range(12)))

    embeds = message.channel.sent_messages[0]["embeds"]
    assert len(embeds) == 2
    assert embeds[-1].description == "Only the first 10 cards were looked up."


async def test_usage_error_is_reported(bot: MTGCardBot) -> None:
    message = await send(bot, "!price")

    embed = message.channel.sent_messages[0]["embeds"][0]
    assert (
        embed.description == "Please provide a card name, e.g. `!price lightning bolt`."
    )


async def test_failed_send_is_logged_not_raised(
    bot: MTGCardBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_resolver(bot, monkeypatch, {"bolt": make_card()})
    response = cast(Any, type("Response", (), {"status": 403, "reason": "no"})())

    class ForbiddenChannel(FakeChannel):
        async def send(self, **kwargs: Any) -> None:
            raise discord.Forbidden(response, "Missing Permissions")

    message = await send(bot, "!bolt", channel=ForbiddenChannel())

    assert message.channel.sent_messages == []


# -- lifecycle ----------------------------------------------------------------


async def test_setup_hook_syncs_commands_and_starts_cleanup(
    bot: MTGCardBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    sync = AsyncMock(return_value=["card", "price"])
    monkeypatch.setattr(bot.tree, "sync", sync)

    await bot.setup_hook()

    sync.assert_awaited_once_with()
    assert bot._cleanup_task is not None and not bot._cleanup_task.done()
    await bot.close()
    assert bot._cleanup_task.done()


async def test_setup_hook_survives_sync_failure_and_can_skip_sync(
    bot: MTGCardBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    sync = AsyncMock(side_effect=RuntimeError("discord down"))
    monkeypatch.setattr(bot.tree, "sync", sync)

    await bot.setup_hook()
    bot.config.sync_commands = False
    await bot.setup_hook()

    assert sync.await_count == 1


async def test_gateway_events_only_log(
    bot: MTGCardBot, caplog: pytest.LogCaptureFixture
) -> None:
    import logging as std_logging

    with caplog.at_level(std_logging.INFO):
        await bot.on_ready()
        await bot.on_disconnect()
        await bot.on_resumed()
        try:
            raise ValueError("handler blew up")
        except ValueError:
            await bot.on_error("on_message")

    messages = [record.getMessage() for record in caplog.records]
    assert "Bot is ready" in messages
    assert any("not in any guilds" in message for message in messages)
    assert "Bot disconnected from Discord gateway" in messages
    assert "Bot resumed Discord gateway session" in messages
    error = next(r for r in caplog.records if r.levelname == "ERROR")
    assert error.exc_info is not None


async def test_cleanup_task_prunes_until_cancelled(
    bot: MTGCardBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    import mtg_card_bot.bot as bot_module

    calls: list[float] = []
    real_sleep = asyncio.sleep

    async def fast_sleep(seconds: float) -> None:
        await real_sleep(0)

    def prune(now: float) -> None:
        calls.append(now)
        if len(calls) == 1:
            raise RuntimeError("transient")

    monkeypatch.setattr(bot_module.asyncio, "sleep", fast_sleep)
    monkeypatch.setattr(bot, "_prune_state", prune)
    task = asyncio.create_task(bot._cleanup_duplicates_periodically())
    while len(calls) < 3:
        await real_sleep(0)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)

    assert len(calls) >= 3


async def test_responders_skip_empty_replies_and_attach_files() -> None:
    from mtg_card_bot.bot import InteractionResponder, MessageResponder

    message = FakeMessage("[[bolt]]")
    await MessageResponder(cast(Any, message)).send(Reply())
    assert message.channel.sent_messages == []

    interaction = FakeInteraction()
    file = discord.File(io.BytesIO(b"x"), filename="cards.jpg")
    await InteractionResponder(cast(Any, interaction)).send(
        Reply([discord.Embed(title="x")], [file])
    )
    assert interaction.followup.sent[0]["files"] == [file]


# -- buttons, search and Phase 4 commands ---------------------------------------


class RecordingChannel(FakeChannel):
    """Returns a sent-message object, as discord.py does."""

    def __init__(self) -> None:
        super().__init__()
        self.returned: list[object] = []

    async def send(self, **kwargs: Any) -> Any:
        await super().send(**kwargs)
        sent = object()
        self.returned.append(sent)
        return sent


async def test_single_card_reply_gets_buttons_and_pages(
    bot: MTGCardBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mtg_card_bot.views import CardView

    bolt, boltwave = make_card(), make_card(name="Boltwave", id="boltwave")

    async def resolve_many(requests: list[CardRequest]) -> list[Resolution]:
        return [
            Resolution(
                requests[0],
                bolt,
                "`bolt` matches 2 cards",
                alternatives=[bolt, boltwave],
                warnings=["Unknown keyword “foo” was ignored."],
            )
        ]

    monkeypatch.setattr(bot.resolver, "resolve_many", resolve_many)
    channel = RecordingChannel()

    message = await send(bot, "!bolt foo:bar", channel=channel)

    sent = message.channel.sent_messages[0]
    view = sent["view"]
    assert isinstance(view, CardView)
    assert view.cards == [bolt, boltwave]
    assert view.requester_id == 1
    assert view.message is channel.returned[0]
    description = sent["embeds"][0].description or ""
    assert "Match 1 of 2" in description
    assert "⚠️ Scryfall: Unknown keyword" in description


async def test_mode_replies_get_buttons_without_paging(
    bot: MTGCardBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_resolver(bot, monkeypatch, {"bolt": make_card()})
    monkeypatch.setattr(bot.resolver, "cheapest_printing", AsyncMock(return_value=None))

    message = await send(bot, "[[$bolt]]")

    view = message.channel.sent_messages[0]["view"]
    assert len(view.cards) == 1


async def test_multi_card_replies_have_no_buttons(
    bot: MTGCardBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_resolver(bot, monkeypatch, {"bolt": make_card(), "opt": make_card(name="Opt")})
    monkeypatch.setattr(
        "mtg_card_bot.bot.compose_card_grid",
        AsyncMock(return_value=io.BytesIO(b"jpeg")),
    )

    message = await send(bot, "[[bolt]] [[opt]]")

    assert "view" not in message.channel.sent_messages[0]


async def test_text_mode_shows_oracle_text(
    bot: MTGCardBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_resolver(bot, monkeypatch, {"bolt": make_card()})

    message = await send(bot, "!text bolt")

    embed = message.channel.sent_messages[0]["embeds"][0]
    assert embed.description == (
        "**Mana Cost:** {R}\n*Instant*\nLightning Bolt deals 3 damage to any target."
    )


def test_search_command_is_planned(bot: MTGCardBot) -> None:
    plan = bot._plan_message("!search t:goblin c:r")
    usage = bot._plan_message("!search")

    assert plan is not None and plan.search == "t:goblin c:r"
    assert usage is not None and "provide a search" in (usage.usage_error or "")


def _search_payload(count: int, **extra: Any) -> Any:
    from mtg_card_bot.scryfall import SearchResult

    result = SearchResult({"total_cards": count, **extra})
    result.data = [make_card(name=f"Goblin {i}", id=f"g{i}") for i in range(count)]
    return result


async def test_search_lists_matches_with_a_scryfall_link(
    bot: MTGCardBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mtg_card_bot.views import SearchView

    search = AsyncMock(return_value=_search_payload(12))
    monkeypatch.setattr(bot.scryfall_client, "search_cards", search)

    message = await send(bot, "!search t:goblin order:usd")

    search.assert_awaited_once_with("t:goblin", "usd", None, unique="prints")
    sent = message.channel.sent_messages[0]
    embed = sent["embeds"][0]
    assert embed.title == "Search: t:goblin order:usd"
    assert embed.url == "https://scryfall.com/search?q=t%3Agoblin+order%3Ausd"
    assert (embed.description or "").startswith("**1.** [Goblin 0]")
    assert isinstance(sent["view"], SearchView)


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (create_error(ErrorType.NOT_FOUND, "none"), "No cards match `t:nothing`."),
        (
            create_error(ErrorType.VALIDATION, "bad syntax"),
            "Scryfall couldn't understand `t:nothing`: bad syntax",
        ),
        (create_error(ErrorType.NETWORK, "down"), "Could not reach Scryfall"),
    ],
)
async def test_search_failures_are_explained(
    bot: MTGCardBot, monkeypatch: pytest.MonkeyPatch, error: Exception, expected: str
) -> None:
    monkeypatch.setattr(
        bot.scryfall_client, "search_cards", AsyncMock(side_effect=error)
    )

    reply = await bot.build_search_reply("t:nothing")

    assert (reply.embeds[0].description or "").startswith(expected)
    assert reply.view is None


async def test_search_needs_terms_beyond_ordering(bot: MTGCardBot) -> None:
    reply = await bot.build_search_reply("order:usd")
    assert reply.embeds[0].description == "Please add something to search for."


async def test_edits_do_not_rerun_searches(
    bot: MTGCardBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    search = AsyncMock(return_value=_search_payload(1))
    monkeypatch.setattr(bot.scryfall_client, "search_cards", search)

    await bot.on_message_edit(
        cast(Any, FakeMessage("!search t:elf")), cast(Any, FakeMessage("!search t:orc"))
    )

    search.assert_not_awaited()


async def test_search_slash_command(
    bot: MTGCardBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        bot.scryfall_client, "search_cards", AsyncMock(return_value=_search_payload(3))
    )
    sent_messages: list[Any] = []

    class WaitingFollowup(FakeFollowup):
        async def send(self, **kwargs: Any) -> Any:
            await super().send(**kwargs)
            sent_messages.append(object())
            return sent_messages[-1]

    interaction = FakeInteraction()
    interaction.followup = WaitingFollowup()
    empty = FakeInteraction()

    await slash(bot, "search").callback(interaction, "t:goblin")
    await slash(bot, "search").callback(empty, "  ")

    sent = interaction.followup.sent[0]
    assert sent["wait"] is True
    assert sent["view"].message is sent_messages[0]
    assert sent["embeds"][0].title == "Search: t:goblin"
    assert empty.response.messages[0]["content"] == "Please provide a search."


async def test_search_slash_command_limits_and_recovers(
    bot: MTGCardBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(bot, "build_search_reply", AsyncMock(side_effect=KeyError()))
    bot.config.command_burst = 1
    first, second = FakeInteraction(), FakeInteraction()

    await slash(bot, "search").callback(first, "t:goblin")
    await slash(bot, "search").callback(second, "t:goblin")

    assert first.followup.sent[0]["embeds"][0].description == (
        "Sorry, something went wrong."
    )
    assert "very quickly" in second.response.messages[0]["content"]


async def test_collector_number_needs_a_set(
    bot: MTGCardBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = record_requests(bot, monkeypatch)
    lonely, numbered = FakeInteraction(), FakeInteraction(user_id=2)

    await slash(bot, "card").callback(lonely, "Sol Ring", number="270")
    await slash(bot, "image").callback(numbered, "", set_code="PLST", number=" ULG-73 ")

    assert "Pick a set" in lonely.response.messages[0]["content"]
    assert seen == [
        CardRequest("", LookupMode.IMAGE, "plst", collector_number="ULG-73")
    ]


@pytest.mark.parametrize("name", ["card", "price", "image", "art"])
def test_printing_commands_offer_set_and_number(bot: MTGCardBot, name: str) -> None:
    params = {param.display_name: param for param in slash(bot, name).parameters}

    assert set(params) == {"card", "set", "number"}
    assert params["set"].autocomplete
    assert not params["number"].required


async def test_set_autocomplete_ranks_codes_then_names(
    bot: MTGCardBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mtg_card_bot.scryfall import CardSet

    sets = [
        CardSet({"code": "mh3", "name": "Modern Horizons 3"}),
        CardSet({"code": "m3c", "name": "Modern Horizons 3 Commander"}),
        CardSet({"code": "lea", "name": "Limited Edition Alpha"}),
        CardSet({"code": "m10", "name": "Magic 2010"}),
    ]
    monkeypatch.setattr(bot.scryfall_client, "get_sets", AsyncMock(return_value=sets))
    complete = slash(bot, "card")._params["set_code"].autocomplete

    by_code = await complete(FakeInteraction(), "m")
    by_name = await complete(FakeInteraction(), "alpha")
    everything = await complete(FakeInteraction(), "")

    # Code matches come first; "Limited Edition Alpha" matches by name.
    assert [choice.value for choice in by_code] == ["mh3", "m3c", "m10", "lea"]
    assert [choice.name for choice in by_name] == ["Limited Edition Alpha (LEA)"]
    assert len(everything) == 4

    monkeypatch.setattr(
        bot.scryfall_client, "get_sets", AsyncMock(side_effect=RuntimeError("down"))
    )
    assert await complete(FakeInteraction(), "m") == []


def test_exact_set_codes_rank_first() -> None:
    from mtg_card_bot.bot import rank_sets
    from mtg_card_bot.scryfall import CardSet

    sets = [
        CardSet({"code": "m3c", "name": "M3 Commander"}),
        CardSet({"code": "m3", "name": "Thing"}),
    ]

    assert [s.code for s in rank_sets(sets, "M3")] == ["m3", "m3c"]


async def test_dev_guild_sync_is_immediate(
    bot: MTGCardBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    sync = AsyncMock(return_value=["card"])
    copied: list[Any] = []
    monkeypatch.setattr(bot.tree, "sync", sync)

    def copy_global_to(*, guild: discord.abc.Snowflake) -> None:
        copied.append(guild)

    monkeypatch.setattr(bot.tree, "copy_global_to", copy_global_to)
    bot.config.dev_guild_id = 1234

    await bot._sync_commands()

    assert [guild.id for guild in copied] == [1234]
    assert sync.await_args is not None
    assert sync.await_args.kwargs["guild"].id == 1234
