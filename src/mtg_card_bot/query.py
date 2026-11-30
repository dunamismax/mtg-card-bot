"""Parsing of card lookup requests from Discord messages.

Everything here is pure string handling so it can be tested without Discord or
Scryfall. The bot understands three request shapes:

* bracket lookups anywhere in a message: ``[[Lightning Bolt]]``
* prefix commands: ``!lightning bolt``, ``!rules counterspell``
* semicolon-separated lists: ``!bolt; counterspell; doom blade``

Bracket lookups accept the modifiers players know from other card bots:
``[[!name]]`` image only, ``[[$name]]`` prices, ``[[?name]]`` rulings,
``[[#name]]`` format legality, and ``[[name|SET]]`` or ``[[name|SET|NUMBER]]``
for a specific printing.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import StrEnum

MAX_CARDS_PER_MESSAGE = 10

RANDOM_WORDS = frozenset({"random", "rand", "r"})
# Scryfall's boolean operators; bare words between filters, not name words.
BOOLEAN_WORDS = frozenset({"or", "and"})

# Every keyword Scryfall's search syntax accepts (https://scryfall.com/docs/syntax),
# plus ``sort`` and ``direction`` which the bot maps onto order/dir itself.
FILTER_KEYS = frozenset(
    {
        "a",
        "art",
        "artist",
        "artists",
        "atag",
        "arttag",
        "b",
        "banned",
        "block",
        "border",
        "c",
        "cheapest",
        "cmc",
        "cn",
        "color",
        "commander",
        "cube",
        "date",
        "def",
        "defense",
        "devotion",
        "dir",
        "direction",
        "display",
        "e",
        "edition",
        "eur",
        "f",
        "flavor",
        "fo",
        "format",
        "frame",
        "ft",
        "fulloracle",
        "function",
        "game",
        "has",
        "id",
        "identity",
        "illustrations",
        "in",
        "include",
        "is",
        "keyword",
        "kw",
        "lang",
        "language",
        "legal",
        "loy",
        "loyalty",
        "m",
        "mana",
        "manavalue",
        "mv",
        "name",
        "new",
        "not",
        "number",
        "oracleid",
        "o",
        "oracle",
        "oracletag",
        "order",
        "otag",
        "paperprints",
        "papersets",
        "pow",
        "power",
        "powtou",
        "prefer",
        "prints",
        "produces",
        "pt",
        "r",
        "rarity",
        "restricted",
        "s",
        "set",
        "sets",
        "sort",
        "st",
        "stamp",
        "t",
        "tix",
        "tou",
        "toughness",
        "type",
        "unique",
        "usd",
        "wm",
        "watermark",
        "year",
    }
)

_TOKEN_RE = re.compile(r'(?:[^\s"]+|"[^"]*"?)+')
_FILTER_RE = re.compile(r"^[-(]*([a-z]+)(?::|!=|<=|>=|=|<|>)(.+)$", re.IGNORECASE)
_BRACKET_RE = re.compile(r"\[\[([^\[\]]+)\]\]")
_CODE_RE = re.compile(r"```.*?```|`[^`\n]*`", re.DOTALL)
_SET_CODE_RE = re.compile(r"^[a-z0-9]{2,6}$", re.IGNORECASE)
_COLLECTOR_NUMBER_RE = re.compile(r"^[0-9a-z★†-]{1,10}$", re.IGNORECASE)
_SORT_VALUE_STRIP = "()[]{}.,;'\""
_REGEX_OPENERS = frozenset(":=<>!")


class LookupMode(StrEnum):
    """What the user wants to see for a card."""

    CARD = "card"
    IMAGE = "image"
    PRICES = "prices"
    RULINGS = "rulings"
    LEGALITY = "legality"
    ART = "art"
    TEXT = "text"


BRACKET_MODIFIERS = {
    "!": LookupMode.IMAGE,
    "$": LookupMode.PRICES,
    "?": LookupMode.RULINGS,
    "#": LookupMode.LEGALITY,
}


@dataclass(frozen=True, slots=True)
class ParsedQuery:
    """A free-text query split into card-name words and Scryfall filters."""

    name: str
    filters: tuple[str, ...] = ()
    order: str | None = None
    direction: str | None = None
    # Every name word and filter in the order typed, without order/dir hints.
    terms: tuple[str, ...] = ()

    @property
    def has_filters(self) -> bool:
        return bool(self.filters) or self.order is not None

    @property
    def search_text(self) -> str:
        """The query for Scryfall's search endpoint, without order/dir hints.

        Terms keep their original order so boolean queries such as
        ``(t:goblin or t:elf)`` reach Scryfall unchanged.
        """
        if self.terms:
            return " ".join(self.terms)
        return " ".join(part for part in (self.name, *self.filters) if part)

    @property
    def filter_text(self) -> str:
        """Only the filters (and boolean operators between them), in order."""
        return " ".join(self.filters)


@dataclass(frozen=True, slots=True)
class CardRequest:
    """One card the user asked for."""

    query: str
    mode: LookupMode = LookupMode.CARD
    set_code: str | None = None
    collector_number: str | None = None
    random: bool = False
    parsed: ParsedQuery = field(init=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "parsed", parse_query(self.query))

    @property
    def key(self) -> tuple[object, ...]:
        """Identity for de-duplication: case and spacing of the query ignored."""
        return (
            self.mode,
            " ".join(self.query.casefold().split()),
            (self.set_code or "").lower(),
            self.collector_number or "",
            self.random,
        )

    @property
    def label(self) -> str:
        """How to refer to this request in replies."""
        if self.random:
            return f"random {self.query}".strip()
        parts = [self.query]
        if self.set_code:
            parts.append(self.set_code.upper())
        if self.collector_number:
            parts.append(self.collector_number)
        return " | ".join(part for part in parts if part)


def tokenize(query: str) -> list[str]:
    """Split on whitespace while keeping quoted phrases such as ``o:"draw a card"``."""
    return _TOKEN_RE.findall(query)


def is_filter_token(token: str) -> bool:
    """Return True when a token is Scryfall search syntax rather than a name word."""
    if token.startswith('!"'):
        return True  # exact-name syntax: !"Lightning Bolt"
    match = _FILTER_RE.match(token)
    return bool(match and match.group(1).lower() in FILTER_KEYS)


def _clean_sort_value(token: str) -> str:
    return token.split(":", 1)[1].strip().strip(_SORT_VALUE_STRIP).lower()


def parse_query(query: str) -> ParsedQuery:
    """Split a query into name words, filters, and order/dir hints."""
    entries: list[tuple[str, bool]] = []  # (token, is Scryfall syntax)
    order: str | None = None
    direction: str | None = None

    for token in tokenize(query.strip()):
        lower = token.lower()
        if lower.startswith(("order:", "sort:")):
            order = _clean_sort_value(token) or order
            continue
        if lower.startswith(("dir:", "direction:")):
            value = _clean_sort_value(token)
            if value in {"asc", "desc", "auto"}:
                direction = value
            continue
        entries.append((token, is_filter_token(token)))

    if any(is_filter for _, is_filter in entries):
        # "or", "and" and bare parentheses join filters; they are not name words.
        entries = [
            (token, is_filter or _is_operator(token)) for token, is_filter in entries
        ]

    return ParsedQuery(
        " ".join(token for token, is_filter in entries if not is_filter),
        tuple(token for token, is_filter in entries if is_filter),
        order,
        direction,
        tuple(token for token, _ in entries),
    )


def _is_operator(token: str) -> bool:
    bare = token.strip("()")
    return not bare or bare.lower() in BOOLEAN_WORDS


def has_filter_parameters(query: str) -> bool:
    """Return True when the query uses Scryfall search syntax."""
    return parse_query(query).has_filters


def _split_printing(text: str) -> tuple[str, list[str]] | None:
    """Split ``name|SET|NUMBER`` at the first ``|`` outside quotes and regexes.

    Scryfall regex filters (``o:/draw|discard/``) and quoted phrases may hold a
    ``|`` of their own, which must stay part of the query.
    """
    in_quote = False
    in_regex = False
    previous = ""
    for index, char in enumerate(text):
        if in_regex:
            if char == "/" and previous != "\\":
                in_regex = False
        elif char == '"':
            in_quote = not in_quote
        elif not in_quote and char == "/" and previous in _REGEX_OPENERS:
            in_regex = True
        elif not in_quote and char == "|":
            return text[:index].strip(), [
                part.strip() for part in text[index + 1 :].split("|")
            ]
        previous = char
    return None


def parse_card_request(
    text: str, *, mode: LookupMode = LookupMode.CARD, allow_modifiers: bool = False
) -> CardRequest | None:
    """Parse ``name``, ``name|SET`` or ``name|SET|NUMBER`` into a request."""
    text = " ".join(text.split())
    if allow_modifiers and text[:1] in BRACKET_MODIFIERS:
        mode = BRACKET_MODIFIERS[text[0]]
        text = text[1:].strip()

    set_code: str | None = None
    collector_number: str | None = None
    printing = _split_printing(text)
    if printing is not None:
        text, extras = printing
        if extras and _SET_CODE_RE.match(extras[0]):
            set_code = extras[0].lower()
            if len(extras) > 1 and _COLLECTOR_NUMBER_RE.match(extras[1]):
                # Collector numbers are case-sensitive on Scryfall (PLST "ULG-73").
                collector_number = extras[1]

    words = text.split()
    if words and words[0].lower() in RANDOM_WORDS:
        rest = " ".join(words[1:])
        # "Random Encounter" is a card; "random t:dragon" is a random lookup.
        if not rest or has_filter_parameters(rest):
            return CardRequest(rest, mode, set_code, random=True)

    if not text and not (set_code and collector_number):
        return None
    return CardRequest(text, mode, set_code, collector_number)


def extract_bracket_requests(content: str) -> list[CardRequest]:
    """Find every ``[[...]]`` lookup outside of code spans, without duplicates."""
    visible = _CODE_RE.sub(" ", content)
    requests: list[CardRequest] = []
    seen: set[tuple[object, ...]] = set()
    for inner in _BRACKET_RE.findall(visible):
        request = parse_card_request(inner, allow_modifiers=True)
        if request is not None and request.key not in seen:
            seen.add(request.key)
            requests.append(request)
    return requests


def split_multi_query(content: str) -> list[str]:
    """Split a semicolon-separated lookup into its non-empty parts."""
    return [part.strip() for part in content.split(";") if part.strip()]


def name_search_query(words: list[str]) -> str:
    """Build a Scryfall query that matches card names containing every word."""
    terms: list[str] = []
    for word in words:
        cleaned = word.replace('"', "").replace("\\", "")
        if cleaned:
            terms.append(f'name:"{cleaned}"')
    return " ".join(terms)
