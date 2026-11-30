# These tests check internal helpers directly.
# pyright: reportPrivateUsage=false
import io
import json
import logging as std_logging
from collections.abc import Iterator

import pytest

from mtg_card_bot import logging


@pytest.fixture
def stream() -> Iterator[io.StringIO]:
    """A buffer for initialize_logger's handler; restores the root logger after."""
    buffer = io.StringIO()
    root = std_logging.getLogger()
    level = root.level
    yield buffer
    if logging._handler is not None:
        root.removeHandler(logging._handler)
        logging._handler = None
    root.setLevel(level)


def test_plain_format_appends_escaped_context(stream: io.StringIO) -> None:
    logging.initialize_logger("info", stream=stream)

    logging.with_component("bot").info(
        "Looking up cards", query="bolt\n[ERROR] forged line", user="Ana\x1b[31m"
    )

    lines = stream.getvalue().splitlines()
    assert len(lines) == 1
    assert lines[0].endswith(
        "[INFO] [bot] Looking up cards "
        "query=bolt\\n[ERROR] forged line user=Ana\\x1b[31m"
    )


def test_plain_format_keeps_unicode_names_readable(stream: io.StringIO) -> None:
    logging.initialize_logger("info", stream=stream)

    logging.with_component("bot").info("Hi", user="Séance 🃏")

    assert stream.getvalue().rstrip().endswith("user=Séance 🃏")


def test_json_format_emits_fields_and_tracebacks(stream: io.StringIO) -> None:
    logging.initialize_logger("debug", json_format=True, stream=stream)
    logger = logging.with_component("scryfall")

    try:
        raise RuntimeError("boom")
    except RuntimeError:
        logger.error("Request failed", status=503, message="shadowed", exc_info=True)

    payload = json.loads(stream.getvalue())
    assert payload["level"] == "ERROR"
    assert payload["logger"] == "scryfall"
    assert payload["message"] == "Request failed"
    assert payload["status"] == 503
    assert payload["field_message"] == "shadowed"
    assert "RuntimeError: boom" in payload["exception"]


def test_json_format_serializes_unusual_values(stream: io.StringIO) -> None:
    logging.initialize_logger("info", json_format=True, stream=stream)

    logging.with_component("x").info("Odd", value={1, 2}.__class__)

    assert json.loads(stream.getvalue())["value"] == "<class 'set'>"


def test_initialize_logger_replaces_its_own_handler(stream: io.StringIO) -> None:
    root = std_logging.getLogger()
    before = list(root.handlers)

    logging.initialize_logger("info", stream=stream)
    logging.initialize_logger("warning", json_format=True, stream=stream)

    added = [handler for handler in root.handlers if handler not in before]
    assert len(added) == 1
    assert isinstance(added[0].formatter, logging.JsonFormatter)
    assert root.level == std_logging.WARNING

    logging.with_component("x").info("hidden")
    assert stream.getvalue() == ""


def test_records_point_at_the_calling_line(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(std_logging.INFO):
        logging.with_component("x").info("where")

    assert caplog.records[0].filename == "test_logging.py"
    assert logging.record_fields(caplog.records[0]) == {}


def test_escape_leaves_printable_text_alone() -> None:
    assert logging.escape("Lightning Bolt") == "Lightning Bolt"
    assert logging.escape("a\tb\rc\u2028") == "a\\tb\\rc\\u2028"
    assert logging.escape(42) == "42"
