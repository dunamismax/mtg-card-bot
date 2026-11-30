# Contributing to MTG Card Bot

## Dev Setup

```bash
git clone https://github.com/dunamismax/mtg-card-bot.git
cd mtg-card-bot

uv python install 3.13
uv sync
uv run pre-commit install
```

## Quality Gates

Every change should pass the local verification flow:

```bash
uv run ruff check .
uv run ruff format --check .
uv run pyright
uv run pytest
```

## Project Layout

```text
src/mtg_card_bot/
  __init__.py
  __main__.py
  bot.py
  config.py
  embeds.py
  errors.py
  grid.py
  logging.py
  lookup.py
  query.py
  scryfall.py
  views.py
tests/
  conftest.py
  test_bot.py
  test_config.py
  test_embeds.py
  test_errors.py
  test_grid.py
  test_logging.py
  test_lookup.py
  test_main.py
  test_query.py
  test_scryfall.py
  test_views.py
```

## Notes

- Keep runtime behavior stable unless the change explicitly calls for new bot behavior.
- Prefer focused tests with mocks over live Discord or Scryfall calls. Build
  cards with `make_card()` from `tests/conftest.py`.
- Pyright runs in strict mode. Tests that check internal helpers opt out of
  `reportPrivateUsage` with a file-level comment; avoid other ignores.
- Respect Scryfall's rate limits (https://scryfall.com/docs/api/rate-limits):
  route every API call through `ScryfallClient` so requests stay spaced.
- Keep packaging and tooling configuration in `pyproject.toml`.
- Note user-visible changes under **Unreleased** in [CHANGELOG.md](CHANGELOG.md).
