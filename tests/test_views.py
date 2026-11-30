from typing import Any
from unittest.mock import AsyncMock

import discord
import pytest

from conftest import make_card
from mtg_card_bot.errors import ErrorType, create_error
from mtg_card_bot.scryfall import Card, SearchResult
from mtg_card_bot.views import NOT_YOURS, SLOW_DOWN, CardView, SearchView


class FakeResponse:
    def __init__(self) -> None:
        self.messages: list[dict[str, Any]] = []
        self.deferred: list[dict[str, Any]] = []
        self.edits: list[dict[str, Any]] = []

    async def send_message(self, content: str | None = None, **kwargs: Any) -> None:
        self.messages.append({"content": content, **kwargs})

    async def defer(self, **kwargs: Any) -> None:
        self.deferred.append(kwargs)

    async def edit_message(self, **kwargs: Any) -> None:
        self.edits.append(kwargs)


class FakeFollowup:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    async def send(self, **kwargs: Any) -> None:
        self.sent.append(kwargs)


class FakeMessage:
    def __init__(self) -> None:
        self.deleted = False
        self.edits: list[dict[str, Any]] = []

    async def delete(self) -> None:
        self.deleted = True

    async def edit(self, **kwargs: Any) -> None:
        self.edits.append(kwargs)


class FakeUser:
    def __init__(self, user_id: int) -> None:
        self.id = user_id


class FakeInteraction:
    def __init__(self, user_id: int = 1) -> None:
        self.user = FakeUser(user_id)
        self.response = FakeResponse()
        self.followup = FakeFollowup()
        self.message = FakeMessage()


def press(view: discord.ui.View, button: Any, user_id: int = 1) -> Any:
    """Press a button as a user; returns the fake interaction to inspect."""
    assert button in view.children
    interaction = FakeInteraction(user_id)
    return interaction, button.callback(interaction)


def card_view(
    cards: list[Card] | None = None, *, allowed: bool = True, **fetchers: Any
) -> CardView:
    return CardView(
        cards or [make_card()],
        requester_id=1,
        allow=lambda user_id: allowed,
        rulings=fetchers.get("rulings", AsyncMock(return_value=[])),
        cheapest=fetchers.get("cheapest", AsyncMock(return_value=None)),
    )


def labels(view: discord.ui.View) -> list[str]:
    return [str(getattr(item, "label", "")) for item in view.children]


async def test_single_card_view_has_detail_buttons_but_no_paging() -> None:
    view = card_view()

    assert labels(view) == [
        "Prices",
        "Rulings",
        "Legality",
        "Oracle Text",
        "Art",
        "Delete",
    ]
    assert view.timeout == 300


async def test_detail_buttons_answer_privately_without_api_calls() -> None:
    rulings = AsyncMock(return_value=[])
    cheapest = AsyncMock(return_value=None)
    view = card_view(rulings=rulings, cheapest=cheapest)

    for button, title in (
        (view.legality, "Lightning Bolt"),
        (view.oracle_text, "Lightning Bolt"),
        (view.art, "Lightning Bolt"),
    ):
        interaction, pending = press(view, button, user_id=99)
        await pending
        message = interaction.response.messages[0]
        assert message["ephemeral"] is True
        assert message["embed"].title == title

    rulings.assert_not_awaited()
    cheapest.assert_not_awaited()


async def test_prices_and_rulings_buttons_fetch_then_follow_up() -> None:
    cheap = make_card(id="cheap", set="m10", prices={"usd": "0.25"})
    ruling = {"source": "wotc", "published_at": "2024-01-01", "comment": "Yes."}
    rulings = AsyncMock(return_value=[ruling])
    cheapest = AsyncMock(return_value=cheap)
    view = card_view(rulings=rulings, cheapest=cheapest)

    prices, pending = press(view, view.prices)
    await pending
    ruled, pending = press(view, view.rulings)
    await pending

    assert prices.response.deferred == [{"ephemeral": True, "thinking": True}]
    assert prices.followup.sent[0]["ephemeral"] is True
    assert "Cheapest paper printing" in {
        str(field.name) for field in prices.followup.sent[0]["embed"].fields
    }
    assert ruled.followup.sent[0]["embed"].title == "Rulings for Lightning Bolt"
    cheapest.assert_awaited_once()
    rulings.assert_awaited_once()


async def test_fetching_buttons_respect_the_rate_limit_and_errors() -> None:
    limited = card_view(allowed=False)
    interaction, pending = press(limited, limited.rulings)
    await pending
    assert interaction.response.messages == [{"content": SLOW_DOWN, "ephemeral": True}]

    broken = card_view(
        rulings=AsyncMock(side_effect=create_error(ErrorType.NETWORK, "down"))
    )
    interaction, pending = press(broken, broken.rulings)
    await pending
    assert interaction.followup.sent[0]["embed"].title == "Error"


async def test_paging_walks_fetched_matches_for_the_requester_only() -> None:
    cards = [make_card(name=f"Bolt {i}", id=f"id-{i}") for i in range(3)]
    view = card_view(cards)
    assert "Prev" in labels(view) and "Next" in labels(view)
    assert view.previous_page.disabled and not view.next_page.disabled

    stranger, pending = press(view, view.next_page, user_id=2)
    await pending
    assert stranger.response.messages == [{"content": NOT_YOURS, "ephemeral": True}]
    assert view.index == 0

    for expected in (1, 2, 2):
        interaction, pending = press(view, view.next_page)
        await pending
        assert view.index == expected
    edit = interaction.response.edits[0]
    assert edit["attachments"] == []
    assert edit["embed"].title == "Bolt 2"
    assert "Match 3 of 3" in (edit["embed"].description or "")
    assert view.next_page.disabled and not view.previous_page.disabled

    interaction, pending = press(view, view.previous_page)
    await pending
    assert view.index == 1


async def test_paged_double_faced_cards_link_their_back_face() -> None:
    dfc = make_card(
        image_uris={},
        card_faces=[
            {"name": "Front", "image_uris": {"png": "front.png"}},
            {"name": "Back", "image_uris": {"png": "back.png"}},
        ],
    )
    view = card_view([make_card(), dfc])

    interaction, pending = press(view, view.next_page)
    await pending

    embed = interaction.response.edits[0]["embed"]
    assert embed.image.url == "front.png"
    assert "[View back face](back.png)" in (embed.description or "")


async def test_only_the_requester_can_delete() -> None:
    view = card_view()

    stranger, pending = press(view, view.delete, user_id=2)
    await pending
    owner, pending = press(view, view.delete)
    await pending

    assert not stranger.message.deleted
    assert owner.message.deleted
    assert view.is_finished()


async def test_timeout_removes_the_buttons() -> None:
    view = card_view()
    message = FakeMessage()
    view.message = message  # type: ignore[assignment]

    await view.on_timeout()

    assert message.edits == [{"view": None}]
    await card_view().on_timeout()  # no message yet: nothing to edit


def test_card_view_needs_a_card() -> None:
    with pytest.raises(ValueError, match="at least one card"):
        CardView(
            [],
            requester_id=1,
            allow=lambda user_id: True,
            rulings=AsyncMock(),
            cheapest=AsyncMock(),
        )


def search_result(count: int) -> SearchResult:
    result = SearchResult({"total_cards": count * 10})
    result.data = [make_card(name=f"Goblin {i}", id=f"g{i}") for i in range(count)]
    return result


async def test_search_view_pages_through_the_fetched_list() -> None:
    view = SearchView("t:goblin", search_result(25), requester_id=1)
    assert view.pages == 3

    edits: list[dict[str, Any]] = []
    for _ in range(3):
        interaction, pending = press(view, view.next_page)
        await pending
        edits.extend(interaction.response.edits)
    assert view.page == 2
    embed = edits[-1]["embed"]
    assert (embed.description or "").startswith("**21.**")
    assert "Page 3 of 3" in (embed.footer.text or "")

    interaction, pending = press(view, view.previous_page, user_id=5)
    await pending
    assert view.page == 2


async def test_short_search_view_has_only_delete() -> None:
    view = SearchView("t:goblin", search_result(4), requester_id=1)

    assert labels(view) == ["Delete"]
    interaction, pending = press(view, view.delete)
    await pending
    assert interaction.message.deleted
