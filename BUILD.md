# BUILD.md

## Purpose

This file is the living execution manual for the post-5.0.0 hardening, hygiene,
testing, and UX improvement pass for MTG Card Bot.

Future agents working on this repository should:

- read [AGENTS.md](AGENTS.md), [README.md](README.md), and
  [CONTRIBUTING.md](CONTRIBUTING.md) first (and [deploy/README.md](deploy/README.md)
  before touching anything under `deploy/`)
- work through the phases below in order unless the owner asks for a specific item
- fix root causes rather than symptoms, and add a regression test that fails
  without the fix
- keep all tests strictly offline (mocks and fakes only; never live Discord or
  Scryfall calls)
- run the full verification contract before every commit and push directly to
  `main` per [AGENTS.md](AGENTS.md)
- check off boxes only after the code, tests, and docs for that item are merged
  and verified
- keep this file accurate as decisions evolve, then delete `BUILD.md` in Phase 5
  once the work is complete and durable guidance lives in stable docs

## Baseline Snapshot

Observed state at `v5.0.0` (`Python 3.13`, `uv`, `discord.py`, `httpx`, `Pillow`):

- Architecture is cleanly split across `src/mtg_card_bot/` (`query.py`,
  `lookup.py`, `scryfall.py`, `embeds.py`, `grid.py`, `bot.py`, `config.py`,
  `logging.py`, `errors.py`, `__main__.py`).
- Quality gates pass cleanly: `ruff check`, `ruff format --check`, `pyright`,
  and `pytest` (`144 passed`, 79% total branch coverage).
- Production runs as a sandboxed systemd service via
  [deploy/mtg-card-bot.service](deploy/mtg-card-bot.service) and immutable
  SHA-pinned releases via [deploy/release](deploy/release).

---

## Phase 1 - Correctness, Rate-Limit Safety, and Shutdown Hardening

**Goal:** Fix confirmed bugs and edge cases in Scryfall rate limiting, card
resolution, query parsing, Discord message limits, and process shutdown, with a
regression test for every fix.

### Work

- [x] **Re-check 429 lockout after sleeping in `ScryfallClient._wait_for_slot`**
      ([src/mtg_card_bot/scryfall.py](src/mtg_card_bot/scryfall.py))
  - After `await asyncio.sleep(delay)`, check `self._blocked_until > time.monotonic()`
    again and raise `self._rate_limited_error()` so already-queued coroutines
    abort instead of firing into an active Scryfall 429 lockout.
  - Decouple strict-endpoint future slot reservations from
    `self._next_slot["default"]` so a burst of `/cards/search` calls does not
    push `/cards/autocomplete` past Discord's 2.5-second autocomplete timeout.
- [x] **Display mana cost for double-faced and modal cards**
      ([src/mtg_card_bot/scryfall.py](src/mtg_card_bot/scryfall.py),
      [src/mtg_card_bot/embeds.py](src/mtg_card_bot/embeds.py))
  - Add `Card.get_mana_cost()` returning `self.mana_cost` when present and
    otherwise joining non-empty `face.mana_cost` values from `self.card_faces`
    with `" // "`.
  - Use `card.get_mana_cost()` in `embeds._cost_line()` so `transform`,
    `modal_dfc`, and `reversible_card` layouts show their mana cost.
- [x] **Apply token filtering and card validation to multi-card batch hits**
      ([src/mtg_card_bot/lookup.py](src/mtg_card_bot/lookup.py),
      [src/mtg_card_bot/scryfall.py](src/mtg_card_bot/scryfall.py))
  - In `CardResolver.resolve_many`, check `card.is_valid_card()` and apply the
    `NON_GAME_LAYOUTS` / `_prefer_real_card` check on `/cards/collection` hits
    so multi-card messages like `[[Ragavan]] [[Lightning Bolt]]` match
    single-card behavior instead of returning a token.
  - Also apply the `NON_GAME_LAYOUTS` check on the default-printing fallback
    branch inside `CardResolver.resolve_name` when `set_code` misses.
  - Wrap `response.json()` in `ScryfallClient.get_cards_by_names` in
    `try ... except ValueError` (matching `_get_json`) and deduplicate requested
    names case-insensitively before batching.
- [x] **Fix Scryfall query parsing and fallback edge cases**
      ([src/mtg_card_bot/query.py](src/mtg_card_bot/query.py),
      [src/mtg_card_bot/lookup.py](src/mtg_card_bot/lookup.py),
      [src/mtg_card_bot/bot.py](src/mtg_card_bot/bot.py))
  - Preserve original token order in `ParsedQuery.search_text` (stripping only
    `order:` / `sort:` / `dir:` / `direction:` tokens) so boolean Scryfall
    queries such as `(t:goblin or t:elf)` are not scrambled into
    `or (t:goblin t:elf)`.
  - Make bracket deduplication in `extract_bracket_requests` and edit diffing in
    `MTGCardBot.on_message_edit` case- and whitespace-insensitive so `[[Bolt]]`
    and `[[bolt]]` collapse into one lookup; update
    [tests/test_query.py](tests/test_query.py) to assert true deduplication.
  - Honor `request.set_code` on random lookups in `CardResolver.resolve_card`
    (for example, `[[random|LEA]]` appends `e:lea` to the random query).
  - Preserve `order:` / `dir:` / `unique="prints"` on typo recovery in
    `CardResolver._resolve_filtered` by checking `if not filters and not parsed.order:`
    instead of returning early whenever `filters` is empty.
  - Preserve or report `set_code` when `CardResolver.resolve_name` falls through
    from an ambiguous fuzzy match to `_name_search` (for example, try filtering
    by `e:<set>` first or note that the requested printing fell back).
  - Avoid truncating Scryfall regex filters containing `|` (such as
    `o:/draw|discard/`) inside `parse_card_request`: only strip `|SET[|NUMBER]`
    when the trailing part is actually a printing specifier outside quotes/regex,
    and preserve original collector-number case (e.g., `PLST` numbers such as
    `MRD-244`) instead of blindly lowercasing.
  - Avoid hijacking real card names starting with `random` (such as
    `[[Random Encounter]]`) in `parse_card_request`: only interpret
    `RANDOM_WORDS` as random when there are no trailing words or the trailing
    tokens contain Scryfall filter syntax.
- [x] **Respect Discord's combined message embed budget and truncation notice**
      ([src/mtg_card_bot/bot.py](src/mtg_card_bot/bot.py),
      [src/mtg_card_bot/embeds.py](src/mtg_card_bot/embeds.py))
  - Enforce Discord's 6,000-character combined embed limit across *all* embeds
    in a single `Reply` (for example, multiple `[[?card]]` rulings lookups in
    one message) so Discord never rejects the message with HTTP 400.
  - Ensure the `truncated=True` warning in `MTGCardBot.build_reply` is not
    silently sliced off by `reply.embeds[:MAX_EMBEDS_PER_MESSAGE]` when 10
    non-`CARD` embeds are already present.
- [x] **Use event-loop-safe signal handling and clean shutdown**
      ([src/mtg_card_bot/__main__.py](src/mtg_card_bot/__main__.py))
  - Replace direct `logger.info` and `shutdown_event.set()` calls inside
    `signal.signal()` with `asyncio.get_running_loop().add_signal_handler(...)`
    (with a `call_soon_threadsafe` fallback on platforms that do not support
    `add_signal_handler`).
  - Close the Discord client cleanly (`await bot.close()` or `async with bot:`)
    before cancelling/awaiting `bot_task` to avoid abrupt mid-task websocket
    teardown.

### Acceptance criteria

- [x] Every bug above has a dedicated offline test that fails without the fix
      and passes with it.
- [x] All four verification gates (`ruff check`, `ruff format --check`,
      `pyright`, `pytest`) pass.
- [x] Any user-visible syntax or behavior refinement is reflected in
      [README.md](README.md) and `embeds.help_embed`.

---

## Phase 2 - Caching, HTTP Pooling, Logging, Config, and Code Hygiene

**Goal:** Reduce latency and redundant Scryfall calls, make structured logging
and config validation genuinely reliable, and remove dead or redundant code.

### Work

- [x] **Pool the card-image HTTP client and cache grid helpers**
      ([src/mtg_card_bot/grid.py](src/mtg_card_bot/grid.py),
      [src/mtg_card_bot/bot.py](src/mtg_card_bot/bot.py))
  - Reuse a persistent `httpx.AsyncClient` for `cards.scryfall.io` downloads
    (closed during `MTGCardBot.close()`) instead of opening and closing a new
    client on every DFC or multi-card lookup.
  - Decorate `_make_rounded_mask` with `functools.lru_cache` so the rounded
    alpha mask is not recomputed for every card in a grid.
  - Use `ImageFont.load_default(size=20)` as the fallback in `_make_placeholder`
    so placeholder text renders crisply even without
    `/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf`.
- [x] **Normalize and unify Scryfall cache keys**
      ([src/mtg_card_bot/scryfall.py](src/mtg_card_bot/scryfall.py))
  - Normalize card names (casefold + collapse whitespace) and lowercase set
    codes before building cache keys in `_named` and `autocomplete` so
    `Lightning Bolt` and `lightning bolt` share cache entries.
  - Share or cross-populate cache entries between `/cards/named` (without
    `set_code`) and `/cards/collection` when the same default printing is
    resolved.
- [x] **Fix structured JSON logging and sanitize log fields**
      ([src/mtg_card_bot/logging.py](src/mtg_card_bot/logging.py),
      [src/mtg_card_bot/bot.py](src/mtg_card_bot/bot.py))
  - Emit structured `kwargs` as top-level JSON fields in `JsonFormatter` (via
    `LogRecord` `extra` attributes) instead of concatenating them into
    `"message"`.
  - Include formatted exception info (`record.exc_info`) in `JsonFormatter`
    output so tracebacks are preserved when `MTG_JSON_LOGGING=true`.
  - Escape newlines and control characters in logged context values (especially
    user-supplied queries and usernames) to prevent log injection in plain-text
    journald logs.
- [x] **Fail fast on bad config values and clean up dead symbols**
      ([src/mtg_card_bot/config.py](src/mtg_card_bot/config.py),
      [src/mtg_card_bot/errors.py](src/mtg_card_bot/errors.py),
      [src/mtg_card_bot/scryfall.py](src/mtg_card_bot/scryfall.py))
  - Raise a clear `ValueError` in `config.py` when numeric environment variables
    (`MTG_COMMAND_COOLDOWN`, `MTG_COMMAND_BURST`, `MTG_CACHE_TTL`) contain
    malformed values instead of silently falling back to defaults.
  - Change `load_env_file` from `if not os.getenv(key):` to
    `if key not in os.environ:` so explicitly empty environment variables (such
    as `MTG_COMMAND_PREFIX=""` to disable prefix commands) are respected.
  - Remove unused symbols (`MTGConfig.bot_name`, `MTGConfig.debug_mode`,
    `ErrorType.DEPENDENCY`, `ErrorType.PERMISSION`,
    `ScryfallClient.get_card_by_exact_name`) unless a real caller is added.
- [x] **Align package metadata and decide on `manage_bot.py`**
      ([pyproject.toml](pyproject.toml),
      [src/mtg_card_bot/__init__.py](src/mtg_card_bot/__init__.py),
      `manage_bot.py`)
  - Update `Development Status :: 4 - Beta` to `5 - Production/Stable` in
    [pyproject.toml](pyproject.toml).
  - Raise `"discord.py>=2.4.0"` in [pyproject.toml](pyproject.toml) to match
    `requires-python = ">=3.13"` (run `uv lock` / `uv sync` if needed).
  - Derive `__version__` in [src/mtg_card_bot/__init__.py](src/mtg_card_bot/__init__.py)
    from `importlib.metadata.version("mtg-card-bot")` with a safe fallback so
    version numbers cannot drift from [pyproject.toml](pyproject.toml).
  - Decision: `manage_bot.py` is retired; `uv run mtg-card-bot` is the local
    entrypoint and systemd runs production.
  - Either retire `manage_bot.py` in favor of `uv run mtg-card-bot`
    or slim it down so its `.env` precedence matches `config.load_env_file` and
    it no longer runs broad `pkill -f` commands. Update [README.md](README.md),
    [CONTRIBUTING.md](CONTRIBUTING.md), and [pyproject.toml](pyproject.toml) in
    the same commit.

### Acceptance criteria

- [x] Card image downloads reuse a pooled `httpx.AsyncClient` closed cleanly on
      bot shutdown.
- [x] Cache hits work across casing/whitespace differences and between single
      and batch lookups.
- [x] `MTG_JSON_LOGGING=true` emits valid JSON with structured top-level keys
      and exception tracebacks when present.
- [x] Invalid numeric env vars fail fast during config validation.
- [x] All verification gates pass.

---

## Phase 3 - Test Coverage & Type-Checking Hardening

**Goal:** Eliminate high-risk test blind spots (slash commands, startup/shutdown,
logging, cache eviction) and tighten static type checks.

### Work

- [x] **Test slash command execution and autocomplete**
      ([tests/test_bot.py](tests/test_bot.py))
  - Exercise `name_autocomplete` (normal matches, >25/100-char clamping,
    timeout, and exception fallback).
  - Exercise `_run_interaction` and each registered slash command (`/card`,
    `/price`, `/rules`, `/legality`, `/art`, `/random`, `/help`) including
    empty-query rejection, rate-limit ephemeral responses, deferred followups,
    and unexpected-error recovery.
- [x] **Close remaining module coverage blind spots**
  - Add a new test module for [src/mtg_card_bot/__main__.py](src/mtg_card_bot/__main__.py)
    (currently 0% coverage) covering config load/validation errors and graceful
    shutdown signaling.
  - Add a new test module for [src/mtg_card_bot/logging.py](src/mtg_card_bot/logging.py)
    (currently 60% coverage) covering `initialize_logger` in plain-text and JSON
    modes, structured fields, exception formatting, and newline escaping.
  - Expand [tests/test_bot.py](tests/test_bot.py) to cover `LookupMode.IMAGE`,
    `LookupMode.ART`, `_add_mode_embed` error recovery, and `truncated=True`
    handling.
  - Expand [tests/test_scryfall.py](tests/test_scryfall.py) to cover
    `search_cards`, `search_card_first` (ordered vs unordered variety pick),
    `get_card_rulings`, and `_TTLCache` expiration and LRU eviction.
  - Rename `test_compose_produces_valid_png` in
    [tests/test_grid.py](tests/test_grid.py) to reflect JPEG output, and move
    the duplicated `make_card()` helpers into [tests/conftest.py](tests/conftest.py).
- [x] **Tighten Pyright to strict mode** ([pyproject.toml](pyproject.toml))
  - Switch `[tool.pyright]` `typeCheckingMode` from `"standard"` to `"strict"`
    and resolve any surfaced typing issues cleanly without blanket ignores.
- [x] **Keep documentation layouts accurate**
      ([README.md](README.md), [CONTRIBUTING.md](CONTRIBUTING.md))
  - Update the `tests/` layout in both [README.md](README.md) and
    [CONTRIBUTING.md](CONTRIBUTING.md) in the same commit as any added or
    renamed test files.

### Acceptance criteria

- [x] Slash commands, autocomplete, `__main__.py`, `logging.py`, and `_TTLCache`
      all have direct offline test coverage.
- [x] Overall branch coverage is substantially above the 79% baseline (target
      90%+ with no 0% modules).
- [x] `uv run pyright` passes cleanly in `strict` mode (or any intentionally
      relaxed rule is explicitly justified in [pyproject.toml](pyproject.toml)).

---

## Phase 4 - High-Value Discord UX & MTG Feature Upgrades

**Goal:** Add focused MTG player ergonomics that leverage data Scryfall already
returns and fit the embed-first, Scryfall-respectful design.

### Work

- [x] **Add interactive Discord UI buttons on card replies**
      ([src/mtg_card_bot/bot.py](src/mtg_card_bot/bot.py),
      [src/mtg_card_bot/embeds.py](src/mtg_card_bot/embeds.py))
  - Attach a timed-out `discord.ui.View` (for example, 5-minute timeout so
    views do not leak memory) to single-card replies with compact action buttons
    (`Prices`, `Rulings`, `Legality`, `Oracle Text`, `Art`, and requester-only
    `Delete`) that respond ephemerally so channels stay clean.
  - Add `Prev` / `Next` pagination buttons for ambiguous matches (e.g.,
    `[[bolt]]`) and search queries, paging through the already-fetched
    `SearchResult.data` with zero extra Scryfall API calls.
- [x] **Surface high-value metadata Scryfall already sends**
      ([src/mtg_card_bot/scryfall.py](src/mtg_card_bot/scryfall.py),
      [src/mtg_card_bot/embeds.py](src/mtg_card_bot/embeds.py))
  - Parse `purchase_uris` (TCGplayer, Cardmarket, Cardhoarder) and
    `related_uris` (EDHREC, Gatherer) on `Card` and render a compact links line
    in `prices_embed` (and optionally `card_embed`).
  - Surface `SearchResult.warnings` in embed notes when Scryfall warns about
    ignored or mistyped filter terms.
  - Support back-face art links (or composed dual art) for double-faced cards in
    `art_embed`, and add an Oracle-text lookup mode (`!text` / `/text`, or via
    the card view button) for mobile readability and accessibility.
- [x] **Add a multi-result search command (`!search` / `/search`)**
      ([src/mtg_card_bot/bot.py](src/mtg_card_bot/bot.py),
      [src/mtg_card_bot/embeds.py](src/mtg_card_bot/embeds.py))
  - Return a numbered list (and optionally a composite grid of the top matches)
    with total match count and a direct Scryfall search URL for deckbuilding
    queries instead of returning only a single random card.
  - Decision: the list pages ten at a time through Scryfall's first page of
    results (no composite grid), so a search costs one request.
- [x] **Slash command parity, dev guild sync, and format list review**
      ([src/mtg_card_bot/bot.py](src/mtg_card_bot/bot.py),
      [src/mtg_card_bot/config.py](src/mtg_card_bot/config.py),
      [src/mtg_card_bot/scryfall.py](src/mtg_card_bot/scryfall.py),
      [.env.example](.env.example))
  - Add `/image` (matching `!image` and `[[!name]]`) and an optional
    `collector_number` option on `/card`, `/price`, and `/art` (plus optional
    `/sets`-cached autocomplete for `set`).
  - Add an optional `MTG_DEV_GUILD_ID` environment variable so local development
    can sync slash commands immediately to one test server without hitting
    Discord's global sync propagation delay or rate limits.
  - Review `FORMAT_NAMES` in [src/mtg_card_bot/scryfall.py](src/mtg_card_bot/scryfall.py)
    and add any desired active formats (such as `premodern`, `alchemy`,
    `standardbrawl`, or `predh`).

### Acceptance criteria

- [x] Every new command, button view, and config variable is covered by offline
      tests.
- [x] Interactive views clean up on timeout and never exceed Scryfall's rate
      limits or trigger unnecessary extra API calls.
- [x] [README.md](README.md), [.env.example](.env.example), and
      `embeds.help_embed` accurately document all new commands, options, and
      environment variables.

---

## Phase 5 - Operations Polish & Documentation Finalization

**Goal:** Keep production releases maintainable on disk, ensure all stable docs
match shipped reality, and retire this file when active build work finishes.

### Work

- [ ] **Add release pruning and minor hardening to `deploy/release`**
      ([deploy/release](deploy/release), [deploy/README.md](deploy/README.md))
  - Add a `prune` subcommand to [deploy/release](deploy/release) (taking the
    deployment lock, refusing to delete the active `current` target, keeping the
    N most recent releases) so copy-linked `.venv` releases do not grow
    `/opt/mtg-card-bot/releases/` without bound.
  - Check `[[ -r "$base/releases/$revision/.revision" ]]` in `check_selection`
    before reading the file so unprepared SHAs fail cleanly without `cat` stderr
    noise.
  - Document the `prune` command in [deploy/README.md](deploy/README.md).
- [ ] **Clean up repository documentation**
      ([README.md](README.md), [CONTRIBUTING.md](CONTRIBUTING.md),
      [deploy/README.md](deploy/README.md))
  - Move the VM-owner maintenance notes at the bottom of [README.md](README.md)
    (`Production verification and maintenance`) into
    [deploy/README.md](deploy/README.md) so [README.md](README.md) stays focused
    on users and contributors.
  - Ensure `tests/conftest.py` and all current source/test files are accurately
    listed in [README.md](README.md) and [CONTRIBUTING.md](CONTRIBUTING.md).
  - Verify every relative link and every path named in all markdown docs exists.
  - Optionally add a `CHANGELOG.md` starting from `v5.0.0`.
- [ ] **Retire `BUILD.md`**
  - Confirm every durable change from Phases 1–5 is captured in
    [README.md](README.md), [CONTRIBUTING.md](CONTRIBUTING.md),
    [deploy/README.md](deploy/README.md), and [AGENTS.md](AGENTS.md).
  - Delete `BUILD.md` once all phases are completed (or explicitly closed out).

### Acceptance criteria

- [ ] [deploy/release](deploy/release) passes shell syntax checks (`bash -n deploy/release`)
      and documents pruning cleanly in [deploy/README.md](deploy/README.md).
- [ ] Every relative link and file path referenced in repository docs exists.
- [ ] `BUILD.md` is removed once it no longer tracks active work.

---

## Verification Contract

Run all four checks before every commit (matching [.github/workflows/ci.yml](.github/workflows/ci.yml)):

```bash
uv sync
uv run ruff check .
uv run ruff format --check .
uv run pyright
uv run pytest
```

Also follow the standing repository rules in [AGENTS.md](AGENTS.md):

- Commit directly to `main` and push with `git push origin main` (never create
  branches, worktrees, or pull requests).
- Never add AI attribution anywhere in commits, code, comments, or docs.
- Never deploy, restart `mtg-card-bot.service`, or read production secrets
  unless explicitly asked by the owner.
