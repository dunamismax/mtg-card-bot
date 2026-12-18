import asyncio
import itertools
from typing import Any

import httpx
import pytest

from mtg_card_bot import errors
from mtg_card_bot.scryfall import Card, ScryfallClient, is_ambiguous_error


async def _make_mock_client(handler: Any) -> ScryfallClient:
    """Create a ScryfallClient with a mock transport and zero retry backoff."""
    client = ScryfallClient()
    client.RETRY_BACKOFF = 0.0  # Eliminate sleep in tests
    client.strict_interval = 0.0
    client.default_interval = 0.0
    await client.client.aclose()
    client.client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), follow_redirects=True
    )
    return client


async def test_get_card_by_name_uses_fuzzy_named_endpoint() -> None:
    captured_url: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured_url["url"] = str(request.url)
        return httpx.Response(
            200,
            json={
                "object": "card",
                "id": "card-id",
                "name": "Lightning Bolt",
                "scryfall_uri": "https://scryfall.com/card/card-id",
            },
        )

    client = ScryfallClient()
    await client.client.aclose()
    client.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))

    try:
        card = await client.get_card_by_name("Lightning Bolt")
    finally:
        await client.close()

    assert card.name == "Lightning Bolt"
    assert captured_url["url"] == (
        "https://api.scryfall.com/cards/named?fuzzy=Lightning%20Bolt"
    )


async def test_get_card_by_name_maps_not_found_errors() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            404,
            json={
                "object": "error",
                "status": 404,
                "code": "not_found",
                "details": "No cards found matching that query.",
                "type": "ambiguous",
            },
        )

    client = ScryfallClient()
    await client.client.aclose()
    client.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))

    try:
        with pytest.raises(errors.MTGError) as exc_info:
            await client.get_card_by_name("Missing Card")
    finally:
        await client.close()

    assert exc_info.value.error_type is errors.ErrorType.NOT_FOUND
    assert exc_info.value.message == "No cards found matching that query."


async def test_request_retries_on_503_then_succeeds() -> None:
    """Verify that a 503 is retried and eventually succeeds."""
    call_count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        if call_count < 2:
            return httpx.Response(503, text="Service Unavailable")
        return httpx.Response(
            200,
            json={
                "object": "card",
                "id": "random-id",
                "name": "Black Lotus",
            },
        )

    client = await _make_mock_client(handler)

    try:
        card = await client.get_random_card()
    finally:
        await client.close()

    assert card.name == "Black Lotus"
    assert call_count == 2


async def test_request_exhausts_retries_on_persistent_503() -> None:
    """Verify that persistent 503s raise after all retries are exhausted."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="Service Unavailable")

    client = await _make_mock_client(handler)

    try:
        with pytest.raises(errors.MTGError) as exc_info:
            await client.get_random_card()
    finally:
        await client.close()

    assert exc_info.value.error_type is errors.ErrorType.API
    assert "temporarily unavailable" in exc_info.value.message.lower()


async def test_request_retries_on_network_error() -> None:
    """Verify that network errors are retried."""
    call_count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        if call_count < 2:
            raise httpx.ConnectError("Connection refused")
        return httpx.Response(
            200,
            json={
                "object": "card",
                "id": "card-id",
                "name": "Sol Ring",
            },
        )

    client = await _make_mock_client(handler)

    try:
        card = await client.get_random_card()
    finally:
        await client.close()

    assert card.name == "Sol Ring"
    assert call_count == 2


async def test_request_does_not_retry_404() -> None:
    """404 is a client error and should not be retried."""
    call_count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        return httpx.Response(
            404,
            json={
                "object": "error",
                "status": 404,
                "code": "not_found",
                "details": "Card not found",
            },
        )

    client = await _make_mock_client(handler)

    try:
        with pytest.raises(errors.MTGError) as exc_info:
            await client.get_card_by_name("doesntexist")
    finally:
        await client.close()

    assert exc_info.value.error_type is errors.ErrorType.NOT_FOUND
    assert call_count == 1  # No retries for 404


def _card_json(name: str, **extra: object) -> dict[str, object]:
    return {"object": "card", "id": f"{name}-id", "name": name, **extra}


async def test_strict_endpoints_are_spaced_to_scryfall_limits() -> None:
    times: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        import time

        times.append(time.monotonic())
        return httpx.Response(200, json=_card_json("Opt"))

    client = await _make_mock_client(handler)
    client.strict_interval = 0.05
    client.default_interval = 0.0
    try:
        await asyncio.gather(*(client.get_random_card() for _ in range(3)))
    finally:
        await client.close()

    gaps = [later - earlier for earlier, later in itertools.pairwise(times)]
    assert len(times) == 3
    assert all(gap >= 0.045 for gap in gaps)


async def test_429_pauses_requests_instead_of_retrying() -> None:
    call_count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        return httpx.Response(429, headers={"Retry-After": "60"})

    client = await _make_mock_client(handler)
    try:
        with pytest.raises(errors.MTGError) as first:
            await client.get_card_by_name("Opt")
        with pytest.raises(errors.MTGError) as second:
            await client.get_card_by_name("Shock")
    finally:
        await client.close()

    assert first.value.error_type is errors.ErrorType.RATE_LIMIT
    assert second.value.error_type is errors.ErrorType.RATE_LIMIT
    assert call_count == 1  # the lockout stops the second request locally


async def test_named_lookups_are_cached_but_random_cards_are_not() -> None:
    paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        return httpx.Response(200, json=_card_json("Opt"))

    client = await _make_mock_client(handler)
    try:
        await client.get_card_by_name("Opt")
        await client.get_card_by_name("Opt")
        await client.get_random_card()
        await client.get_random_card()
    finally:
        await client.close()

    assert paths == ["/cards/named", "/cards/random", "/cards/random"]


async def test_fuzzy_lookup_passes_set_code() -> None:
    urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        urls.append(str(request.url))
        return httpx.Response(200, json=_card_json("Sol Ring"))

    client = await _make_mock_client(handler)
    try:
        await client.get_card_by_name("sol ring", "lea")
        await client.get_card_by_set_number("LEA", "270")
    finally:
        await client.close()

    assert urls == [
        "https://api.scryfall.com/cards/named?fuzzy=sol%20ring&set=lea",
        "https://api.scryfall.com/cards/lea/270",
    ]


async def test_collection_lookup_matches_full_and_face_names() -> None:
    bodies: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        import json

        bodies.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "object": "list",
                "not_found": [{"name": "nope"}],
                "data": [
                    _card_json("Lightning Bolt"),
                    _card_json(
                        "Delver of Secrets // Insectile Aberration",
                        card_faces=[
                            {"name": "Delver of Secrets"},
                            {"name": "Insectile Aberration"},
                        ],
                    ),
                ],
            },
        )

    client = await _make_mock_client(handler)
    try:
        found = await client.get_cards_by_names(
            ["lightning  BOLT", "Delver of Secrets", "nope"]
        )
        # Second call is answered from the cache
        again = await client.get_cards_by_names(["Lightning Bolt"])
    finally:
        await client.close()

    assert len(bodies) == 1
    assert found["lightning bolt"].name == "Lightning Bolt"
    assert found["delver of secrets"].name.startswith("Delver of Secrets")
    assert "nope" not in found
    assert again["lightning bolt"].name == "Lightning Bolt"


async def test_ambiguous_fuzzy_errors_are_detectable() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            404,
            json={
                "object": "error",
                "status": 404,
                "code": "not_found",
                "type": "ambiguous",
                "details": "Too many cards match ambiguous name “bolt”.",
            },
        )

    client = await _make_mock_client(handler)
    try:
        with pytest.raises(errors.MTGError) as exc_info:
            await client.get_card_by_name("bolt")
    finally:
        await client.close()

    assert is_ambiguous_error(exc_info.value)


async def test_autocomplete_skips_short_input() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"object": "catalog", "data": ["Opt"]})

    client = await _make_mock_client(handler)
    try:
        assert await client.autocomplete("o") == []
        assert await client.autocomplete("op") == ["Opt"]
    finally:
        await client.close()


def test_card_price_summary_and_display() -> None:
    card = Card(
        {
            "object": "card",
            "name": "Opt",
            "prices": {"usd": "0.1", "usd_foil": "0.5", "eur": None, "tix": "0.02"},
        }
    )
    assert card.get_price_display() == "$0.10"
    assert card.get_price_summary() == "$0.10 · $0.50 foil · 0.02 tix"

    foil_only = Card({"object": "card", "name": "X", "prices": {"usd_foil": "2"}})
    assert foil_only.get_price_display() == "$2.00 (foil)"
    assert Card({"object": "card", "name": "Y"}).get_price_display() == ""


def test_card_legality_groups() -> None:
    card = Card(
        {
            "object": "card",
            "name": "Sol Ring",
            "legalities": {
                "commander": "legal",
                "vintage": "restricted",
                "legacy": "banned",
                "modern": "not_legal",
            },
        }
    )
    groups = card.get_legality_groups()
    assert groups["legal"] == ["Commander"]
    assert groups["restricted"] == ["Vintage"]
    assert groups["banned"] == ["Legacy"]
    assert card.get_format_legalities() == "Commander"


def test_double_faced_card_images_and_rules_text() -> None:
    card = Card(
        {
            "object": "card",
            "name": "Delver of Secrets // Insectile Aberration",
            "set_name": "Innistrad",
            "set": "isd",
            "collector_number": "51",
            "card_faces": [
                {
                    "name": "Delver of Secrets",
                    "mana_cost": "{U}",
                    "type_line": "Creature — Human Wizard",
                    "oracle_text": "Transform it.",
                    "power": "1",
                    "toughness": "1",
                    "image_uris": {"normal": "front.jpg", "art_crop": "art.jpg"},
                },
                {
                    "name": "Insectile Aberration",
                    "type_line": "Creature — Human Insect",
                    "oracle_text": "Flying",
                    "power": "3",
                    "toughness": "2",
                    "image_uris": {"normal": "back.jpg"},
                },
            ],
        }
    )

    assert card.get_face_image_urls(("normal",)) == ["front.jpg", "back.jpg"]
    assert card.get_best_image_url() == "front.jpg"
    assert card.get_art_crop_url() == "art.jpg"
    assert card.name_keys() == {
        "delver of secrets // insectile aberration",
        "delver of secrets",
        "insectile aberration",
    }
    assert card.get_printing_label() == "Innistrad (ISD) #51"
    rules = card.get_rules_text()
    assert "**Delver of Secrets {U}**" in rules
    assert "**3/2**" in rules


async def test_queued_requests_abort_during_a_429_lockout() -> None:
    call_count = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        # Answer after the second request has reserved its slot and is waiting.
        await asyncio.sleep(0.01)
        return httpx.Response(429)

    client = await _make_mock_client(handler)
    client.strict_interval = 0.05
    try:
        results = await asyncio.gather(
            client.get_card_by_name("Opt"),
            client.get_card_by_name("Shock"),
            return_exceptions=True,
        )
    finally:
        await client.close()

    assert call_count == 1
    assert all(
        isinstance(result, errors.MTGError)
        and result.error_type is errors.ErrorType.RATE_LIMIT
        for result in results
    )


async def test_autocomplete_is_not_queued_behind_strict_searches() -> None:
    import time

    finished: dict[str, float] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        finished[str(request.url)] = time.monotonic()
        if request.url.path == "/cards/autocomplete":
            return httpx.Response(200, json={"object": "catalog", "data": ["Opt"]})
        return httpx.Response(200, json={"object": "list", "data": []})

    client = await _make_mock_client(handler)
    client.strict_interval = 0.2
    client.default_interval = 0.01
    try:
        started = time.monotonic()
        searches = [
            asyncio.create_task(client.search_cards(f"t:goblin mv={n}"))
            for n in range(5)
        ]
        await asyncio.sleep(0)
        names = await client.autocomplete("op")
        autocomplete_elapsed = time.monotonic() - started
        await asyncio.gather(*searches)
    finally:
        await client.close()

    assert names == ["Opt"]
    # Five strict searches need 0.8 s; autocomplete fits between them.
    assert autocomplete_elapsed < 0.15
    assert max(finished.values()) - started >= 0.75


async def test_collection_lookup_rejects_unreadable_json() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"<html>oops</html>")

    client = await _make_mock_client(handler)
    try:
        with pytest.raises(errors.MTGError) as exc_info:
            await client.get_cards_by_names(["Opt", "Shock"])
    finally:
        await client.close()

    assert exc_info.value.error_type is errors.ErrorType.API


async def test_collection_lookup_dedupes_names_ignoring_case() -> None:
    import json

    bodies: list[dict[str, list[dict[str, str]]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json={"data": [_card_json("Lightning Bolt")]})

    client = await _make_mock_client(handler)
    try:
        found = await client.get_cards_by_names(
            ["Lightning Bolt", "lightning  bolt", "LIGHTNING BOLT"]
        )
    finally:
        await client.close()

    assert bodies == [{"identifiers": [{"name": "Lightning Bolt"}]}]
    assert list(found) == ["lightning bolt"]


async def test_set_number_lookup_keeps_collector_number_case() -> None:
    urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        urls.append(str(request.url))
        return httpx.Response(200, json=_card_json("Lightning Bolt"))

    client = await _make_mock_client(handler)
    try:
        await client.get_card_by_set_number("PLST", "ULG-73")
    finally:
        await client.close()

    assert urls == ["https://api.scryfall.com/cards/plst/ULG-73"]


def test_mana_cost_joins_faces_of_modal_cards() -> None:
    mdfc = Card(
        {
            "object": "card",
            "name": "Sea Gate Restoration // Sea Gate, Reborn",
            "layout": "modal_dfc",
            "card_faces": [
                {"name": "Sea Gate Restoration", "mana_cost": "{4}{U}{U}{U}"},
                {"name": "Sea Gate, Reborn", "mana_cost": ""},
            ],
        }
    )
    split = Card(
        {"object": "card", "name": "Fire // Ice", "mana_cost": "{1}{R} // {1}{U}"}
    )
    transform = Card(
        {
            "object": "card",
            "name": "Delver of Secrets // Insectile Aberration",
            "card_faces": [
                {"name": "Delver of Secrets", "mana_cost": "{U}"},
                {"name": "Insectile Aberration", "mana_cost": ""},
            ],
        }
    )
    reversible = Card(
        {
            "object": "card",
            "name": "Zndrsplt // Zndrsplt",
            "layout": "reversible_card",
            "card_faces": [
                {"name": "Zndrsplt", "mana_cost": "{2}{U}"},
                {"name": "Zndrsplt", "mana_cost": "{2}{U}"},
            ],
        }
    )

    assert mdfc.get_mana_cost() == "{4}{U}{U}{U}"
    assert split.get_mana_cost() == "{1}{R} // {1}{U}"
    assert transform.get_mana_cost() == "{U}"
    assert reversible.get_mana_cost() == "{2}{U} // {2}{U}"


async def test_name_cache_ignores_case_and_spacing() -> None:
    paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        if request.url.path == "/cards/autocomplete":
            return httpx.Response(200, json={"data": ["Opt"]})
        return httpx.Response(200, json=_card_json("Lightning Bolt"))

    client = await _make_mock_client(handler)
    try:
        await client.get_card_by_name("Lightning Bolt")
        await client.get_card_by_name("  lightning   BOLT ")
        await client.get_card_by_name("Lightning Bolt", "LEA")
        await client.get_card_by_name("lightning bolt", "lea")
        await client.autocomplete("Op")
        await client.autocomplete("op")
    finally:
        await client.close()

    assert paths == ["/cards/named", "/cards/named", "/cards/autocomplete"]


async def test_single_and_batch_lookups_share_cache_entries() -> None:
    paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        if request.url.path == "/cards/collection":
            return httpx.Response(
                200, json={"data": [_card_json("Opt"), _card_json("Shock")]}
            )
        return httpx.Response(200, json=_card_json("Lightning Bolt"))

    client = await _make_mock_client(handler)
    try:
        await client.get_card_by_name("lightning bolt")
        batch = await client.get_cards_by_names(["Lightning Bolt"])
        await client.get_cards_by_names(["Opt", "Shock"])
        single = await client.get_card_by_name("opt")
    finally:
        await client.close()

    assert paths == ["/cards/named", "/cards/collection"]
    assert batch["lightning bolt"].name == "Lightning Bolt"
    assert single.name == "Opt"


async def test_tokens_are_not_shared_between_caches() -> None:
    paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        return httpx.Response(
            200,
            json={"data": [_card_json("Treasure", layout="token")]}
            if request.url.path == "/cards/collection"
            else _card_json("Treasure", layout="token"),
        )

    client = await _make_mock_client(handler)
    try:
        await client.get_card_by_name("treasure")
        await client.get_cards_by_names(["Treasure"])
    finally:
        await client.close()

    assert paths == ["/cards/named", "/cards/collection"]


async def test_search_builds_the_endpoint_and_parses_results() -> None:
    urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        urls.append(str(request.url))
        return httpx.Response(
            200,
            json={
                "object": "list",
                "total_cards": 2,
                "has_more": False,
                "warnings": ["Invalid expression “x:y” was ignored."],
                "data": [_card_json("Goblin Guide"), _card_json("Goblin King")],
            },
        )

    client = await _make_mock_client(handler)
    try:
        result = await client.search_cards(
            "t:goblin", order="usd", direction="desc", page=2, unique="prints"
        )
        with pytest.raises(errors.MTGError) as exc_info:
            await client.search_cards("")
    finally:
        await client.close()

    assert urls == [
        "https://api.scryfall.com/cards/search?q=t%3Agoblin&order=usd&dir=desc"
        "&unique=prints&page=2"
    ]
    assert result.total_cards == 2
    assert [card.name for card in result.data] == ["Goblin Guide", "Goblin King"]
    assert result.warnings == ["Invalid expression “x:y” was ignored."]
    assert exc_info.value.error_type is errors.ErrorType.VALIDATION


async def test_search_card_first_orders_or_varies(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if "nothing" in str(request.url):
            return httpx.Response(200, json={"total_cards": 0, "data": []})
        return httpx.Response(
            200,
            json={
                "total_cards": 2,
                "data": [_card_json("First"), _card_json("Second")],
            },
        )

    picks: list[list[str]] = []

    def choice(cards: list[Card]) -> Card:
        picks.append([card.name for card in cards])
        return cards[-1]

    monkeypatch.setattr("mtg_card_bot.scryfall.random.choice", choice)
    client = await _make_mock_client(handler)
    try:
        ordered = await client.search_card_first("t:goblin", order="usd")
        unordered = await client.search_card_first("t:elf")
        with pytest.raises(errors.MTGError) as exc_info:
            await client.search_card_first("nothing")
    finally:
        await client.close()

    assert ordered.name == "First"
    assert unordered.name == "Second"
    assert picks == [["First", "Second"]]
    assert exc_info.value.error_type is errors.ErrorType.NOT_FOUND


async def test_rulings_lookup() -> None:
    paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        return httpx.Response(200, json={"data": [{"comment": "Yes."}]})

    client = await _make_mock_client(handler)
    try:
        rulings = await client.get_card_rulings("abc-123")
        with pytest.raises(errors.MTGError):
            await client.get_card_rulings("")
    finally:
        await client.close()

    assert paths == ["/cards/abc-123/rulings"]
    assert rulings == [{"comment": "Yes."}]


def test_ttl_cache_expires_entries(monkeypatch: pytest.MonkeyPatch) -> None:
    from mtg_card_bot.scryfall import _TTLCache  # pyright: ignore[reportPrivateUsage]

    now = [100.0]
    monkeypatch.setattr("mtg_card_bot.scryfall.time.monotonic", lambda: now[0])
    cache = _TTLCache(max_entries=10, ttl=5)
    cache.set("a", 1)

    now[0] = 104.0
    assert cache.get("a") == 1
    now[0] = 106.0
    assert cache.get("a") is None
    assert len(cache) == 0


def test_ttl_cache_evicts_least_recently_used() -> None:
    from mtg_card_bot.scryfall import _TTLCache  # pyright: ignore[reportPrivateUsage]

    cache = _TTLCache(max_entries=2, ttl=60)
    cache.set("a", 1)
    cache.set("b", 2)
    assert cache.get("a") == 1  # "b" is now the oldest
    cache.set("c", 3)

    assert cache.get("b") is None
    assert cache.get("a") == 1
    assert cache.get("c") == 3
    cache.clear()
    assert len(cache) == 0


def test_disabled_cache_stores_nothing() -> None:
    from mtg_card_bot.scryfall import _TTLCache  # pyright: ignore[reportPrivateUsage]

    cache = _TTLCache(max_entries=10, ttl=0)
    cache.set("a", 1)
    assert cache.get("a") is None


async def test_pick_from_search_picks_randomly_without_an_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        names = ["A", "B", "C"]
        return httpx.Response(
            200, json={"total_cards": 3, "data": [_card_json(n) for n in names]}
        )

    def second(cards: list[Card]) -> Card:
        return cards[1]

    monkeypatch.setattr("mtg_card_bot.scryfall.random.choice", second)
    client = await _make_mock_client(handler)
    try:
        card, result = await client.pick_from_search("t:elf")
    finally:
        await client.close()

    assert card.name == "B"
    assert [c.name for c in result.data] == ["A", "B", "C"]


async def test_sets_are_listed_and_cached() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            200,
            json={
                "data": [
                    {"code": "mh3", "name": "Modern Horizons 3", "card_count": 303},
                    "not a set",
                ]
            },
        )

    client = await _make_mock_client(handler)
    try:
        sets = await client.get_sets()
        await client.get_sets()
    finally:
        await client.close()

    assert calls == 1
    assert [(s.code, s.name, s.card_count) for s in sets] == [
        ("mh3", "Modern Horizons 3", 303)
    ]


def test_links_and_formats() -> None:
    from mtg_card_bot.scryfall import FORMAT_NAMES, search_url

    assert {"premodern", "predh", "standardbrawl", "alchemy"} <= set(FORMAT_NAMES)
    assert (
        search_url("t:goblin c:r") == "https://scryfall.com/search?q=t%3Agoblin+c%3Ar"
    )
    card = Card(
        {
            "object": "card",
            "name": "Opt",
            "purchase_uris": {"cardmarket": "https://mkm.example"},
            "card_faces": [
                {"name": "A", "image_uris": {"art_crop": "a.jpg"}},
                {"name": "B", "image_uris": {"art_crop": "b.jpg"}},
            ],
        }
    )
    assert card.get_purchase_links() == [("Cardmarket", "https://mkm.example")]
    assert card.get_related_links() == []
    assert card.get_face_art_urls() == ["a.jpg", "b.jpg"]
