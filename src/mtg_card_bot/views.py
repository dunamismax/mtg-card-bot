"""Buttons under bot replies.

:class:`CardView` sits under a single-card reply. Its detail buttons answer
privately (ephemeral), so a channel only ever shows the card itself; ◀ and ▶
page through matches the lookup already fetched, and Delete removes the reply.
:class:`SearchView` pages through a ``!search`` list.

Paging uses data already in memory and never calls Scryfall. Prices and
Rulings make at most one cached request each and count against the user's
lookup rate limit. Views time out after a few minutes; the buttons are then
removed from the message and discord.py forgets the view.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from contextlib import suppress
from typing import Any

import discord

from . import embeds, logging
from .scryfall import Card, SearchResult

VIEW_TIMEOUT = 5 * 60
SLOW_DOWN = "You're looking up cards very quickly. Try again in a few seconds."
NOT_YOURS = "Only the person who asked for this can do that."

logger = logging.with_component("views")

RulingsFetcher = Callable[[Card], Awaitable[list[dict[str, Any]]]]
CheapestFetcher = Callable[[Card], Awaitable[Card | None]]
RateCheck = Callable[[int], bool]


class OwnedView(discord.ui.View):
    """A view that knows who asked for the reply and which message it is on."""

    def __init__(self, requester_id: int, *, timeout: float = VIEW_TIMEOUT) -> None:
        super().__init__(timeout=timeout)
        self.requester_id = requester_id
        self.message: discord.Message | discord.WebhookMessage | None = None

    async def _reject_others(self, interaction: discord.Interaction) -> bool:
        """Tell anyone but the requester that this button is not theirs."""
        if interaction.user.id == self.requester_id:
            return False
        await interaction.response.send_message(NOT_YOURS, ephemeral=True)
        return True

    async def delete_reply(self, interaction: discord.Interaction) -> None:
        if await self._reject_others(interaction):
            return
        self.stop()
        await interaction.response.defer()
        if interaction.message is not None:
            with suppress(discord.HTTPException):
                await interaction.message.delete()

    async def on_timeout(self) -> None:
        """Remove the buttons once the view stops listening."""
        if self.message is not None:
            with suppress(discord.HTTPException):
                await self.message.edit(view=None)


class CardView(OwnedView):
    """Detail buttons, paging, and Delete for a single-card reply."""

    def __init__(
        self,
        cards: list[Card],
        *,
        requester_id: int,
        allow: RateCheck,
        rulings: RulingsFetcher,
        cheapest: CheapestFetcher,
        timeout: float = VIEW_TIMEOUT,
    ) -> None:
        if not cards:
            raise ValueError("CardView needs at least one card")
        super().__init__(requester_id, timeout=timeout)
        self.cards = cards
        self.index = 0
        self._allow = allow
        self._rulings = rulings
        self._cheapest = cheapest
        if len(cards) < 2:
            self.remove_item(self.previous_page)
            self.remove_item(self.next_page)
        self._update_paging()

    @property
    def card(self) -> Card:
        return self.cards[self.index]

    def _update_paging(self) -> None:
        self.previous_page.disabled = self.index == 0
        self.next_page.disabled = self.index >= len(self.cards) - 1

    def page_embed(self) -> discord.Embed:
        """The card embed for the current page (front image, back face linked)."""
        card = self.card
        faces = card.get_face_image_urls()
        return embeds.card_embed(
            card,
            image_url=faces[0] if faces else None,
            back_face_url=faces[1] if len(faces) > 1 else None,
            page=(self.index, len(self.cards)),
        )

    async def _show(
        self, interaction: discord.Interaction, embed: discord.Embed
    ) -> None:
        await interaction.response.send_message(embed=embed, ephemeral=True)

    async def _fetch_and_show(
        self,
        interaction: discord.Interaction,
        build: Callable[[], Awaitable[discord.Embed]],
    ) -> None:
        if not self._allow(interaction.user.id):
            await interaction.response.send_message(SLOW_DOWN, ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            embed = await build()
        except Exception as e:
            logger.warning("Card button lookup failed", error=str(e))
            embed = embeds.error_embed("Sorry, Scryfall couldn't answer right now.")
        await interaction.followup.send(embed=embed, ephemeral=True)

    @discord.ui.button(label="Prices", emoji="💲", row=0)
    async def prices(
        self, interaction: discord.Interaction, button: discord.ui.Button[CardView]
    ) -> None:
        card = self.card

        async def build() -> discord.Embed:
            return embeds.prices_embed(card, cheapest=await self._cheapest(card))

        await self._fetch_and_show(interaction, build)

    @discord.ui.button(label="Rulings", emoji="📜", row=0)
    async def rulings(
        self, interaction: discord.Interaction, button: discord.ui.Button[CardView]
    ) -> None:
        card = self.card

        async def build() -> discord.Embed:
            return embeds.rulings_embed(card, await self._rulings(card))

        await self._fetch_and_show(interaction, build)

    @discord.ui.button(label="Legality", emoji="⚖️", row=0)
    async def legality(
        self, interaction: discord.Interaction, button: discord.ui.Button[CardView]
    ) -> None:
        await self._show(interaction, embeds.legality_embed(self.card))

    @discord.ui.button(label="Oracle Text", emoji="📝", row=0)
    async def oracle_text(
        self, interaction: discord.Interaction, button: discord.ui.Button[CardView]
    ) -> None:
        await self._show(interaction, embeds.text_embed(self.card))

    @discord.ui.button(label="Art", emoji="🎨", row=0)
    async def art(
        self, interaction: discord.Interaction, button: discord.ui.Button[CardView]
    ) -> None:
        await self._show(interaction, embeds.art_embed(self.card))

    @discord.ui.button(label="Prev", emoji="◀️", row=1)
    async def previous_page(
        self, interaction: discord.Interaction, button: discord.ui.Button[CardView]
    ) -> None:
        await self._turn(interaction, -1)

    @discord.ui.button(label="Next", emoji="▶️", row=1)
    async def next_page(
        self, interaction: discord.Interaction, button: discord.ui.Button[CardView]
    ) -> None:
        await self._turn(interaction, 1)

    @discord.ui.button(
        label="Delete", emoji="🗑️", style=discord.ButtonStyle.danger, row=1
    )
    async def delete(
        self, interaction: discord.Interaction, button: discord.ui.Button[CardView]
    ) -> None:
        await self.delete_reply(interaction)

    async def _turn(self, interaction: discord.Interaction, step: int) -> None:
        if await self._reject_others(interaction):
            return
        self.index = max(0, min(len(self.cards) - 1, self.index + step))
        self._update_paging()
        # attachments=[] drops a composed double-faced image from the first page.
        await interaction.response.edit_message(
            embed=self.page_embed(), attachments=[], view=self
        )


class SearchView(OwnedView):
    """◀ ▶ paging through the first page of ``!search`` results, and Delete."""

    def __init__(
        self,
        query: str,
        result: SearchResult,
        *,
        requester_id: int,
        timeout: float = VIEW_TIMEOUT,
    ) -> None:
        super().__init__(requester_id, timeout=timeout)
        self.query = query
        self.result = result
        self.page = 0
        self.pages = embeds.search_page_count(result)
        if self.pages < 2:
            self.remove_item(self.previous_page)
            self.remove_item(self.next_page)
        self._update_paging()

    def _update_paging(self) -> None:
        self.previous_page.disabled = self.page == 0
        self.next_page.disabled = self.page >= self.pages - 1

    def page_embed(self) -> discord.Embed:
        return embeds.search_embed(self.query, self.result, page=self.page)

    @discord.ui.button(label="Prev", emoji="◀️")
    async def previous_page(
        self, interaction: discord.Interaction, button: discord.ui.Button[SearchView]
    ) -> None:
        await self._turn(interaction, -1)

    @discord.ui.button(label="Next", emoji="▶️")
    async def next_page(
        self, interaction: discord.Interaction, button: discord.ui.Button[SearchView]
    ) -> None:
        await self._turn(interaction, 1)

    @discord.ui.button(label="Delete", emoji="🗑️", style=discord.ButtonStyle.danger)
    async def delete(
        self, interaction: discord.Interaction, button: discord.ui.Button[SearchView]
    ) -> None:
        await self.delete_reply(interaction)

    async def _turn(self, interaction: discord.Interaction, step: int) -> None:
        if await self._reject_others(interaction):
            return
        self.page = max(0, min(self.pages - 1, self.page + step))
        self._update_paging()
        await interaction.response.edit_message(embed=self.page_embed(), view=self)
