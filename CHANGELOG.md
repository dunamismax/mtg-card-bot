# Changelog

Notable changes to MTG Card Bot. Versions follow the `version` in
[pyproject.toml](pyproject.toml); releases are tagged `vX.Y.Z`.

## Unreleased

### Added

- Buttons under single-card replies: Prices, Rulings, Legality, Oracle Text
  and Art answer privately; Prev and Next page through the other matches of an
  ambiguous name or search without new Scryfall requests; the requester can
  delete the reply. Buttons go away after five minutes.
- `!search` and `/search` list the matches of a Scryfall search ten at a time,
  with a link to every match on Scryfall.
- `!text` and `/text` show a card's Oracle text; `/image` matches `!image`.
- `/card`, `/price`, `/image` and `/art` take a collector number; set options
  autocomplete from Scryfall's set list.
- Price replies link to TCGplayer, Cardmarket, Cardhoarder, EDHREC and
  Gatherer. Art replies link the back face's art.
- Scryfall's warnings about ignored or mistyped search terms appear in replies.
- Legality lists Standard Brawl, Alchemy, Premodern and PreDH.
- `MTG_DEV_GUILD_ID` registers slash commands in one test server instantly.
- `deploy/release prune KEEP` removes old releases, always keeping the active
  one.

### Fixed

- Requests queued behind a Scryfall HTTP 429 abort instead of firing into the
  lockout, and autocomplete no longer waits behind a backlog of searches.
- Modal and transform double-faced cards show their mana cost.
- Multi-card lookups no longer return tokens (`[[Ragavan]]` finds the card).
- Boolean searches such as `(t:goblin or t:elf)` keep their order; a `|`
  inside a regex or quotes stays in the query; `[[Random Encounter]]` is a
  card, not a random lookup; `[[random|MH3]]` honors the set; collector numbers
  keep their case (`[[Bolt|PLST|ULG-73]]`).
- `[[Bolt]] [[bolt]]` is looked up once, and editing only the case of a lookup
  does not repeat it.
- Typo recovery keeps `order:` and `dir:`; ambiguous names with a set code try
  that set first.
- Replies stay inside Discord's 6,000-character and 10-embed limits and keep
  the "only the first 10 cards" notice.
- Shutdown signals are handled on the event loop, and the Discord session is
  closed before the bot exits.
- JSON logs carry context as fields and include tracebacks; plain logs escape
  newlines and control characters in user text.
- Malformed numeric or boolean settings stop the bot at startup, and an
  environment variable set to an empty string (such as `MTG_COMMAND_PREFIX=`)
  wins over `.env`.

### Changed

- Card images download through one pooled HTTP client, and Scryfall cache
  entries are shared across letter case and between single and batch lookups.
- `manage_bot.py` is gone; run the bot with `uv run mtg-card-bot`.
- Requires `discord.py` 2.4 or newer; the package is marked
  Production/Stable and reads its version from `pyproject.toml`.
- Pyright runs in strict mode; branch coverage is above 90%.

## 5.0.0 - 2026-11-18

Scryfall rate-limit compliance, lookup fallbacks for typos and ambiguous names,
slash commands, and the price, rulings, legality, art and image lookup modes
added since 4.0.0.
