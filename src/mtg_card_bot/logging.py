"""Component loggers with structured key/value context.

``Logger`` attaches keyword arguments to each record. The plain-text format
appends them as ``key=value`` pairs with control characters escaped, so user
text (card queries, usernames) cannot forge extra journal lines. The JSON
format emits them as top-level fields and includes tracebacks.
"""

from __future__ import annotations

import json
import logging
import sys
from typing import Any, TextIO, cast

FIELDS_ATTR = "mtg_fields"
_ESCAPES = {"\n": "\\n", "\r": "\\r", "\t": "\\t"}
_RESERVED_KEYS = frozenset({"timestamp", "level", "logger", "message", "exception"})
LEVELS = {
    "debug": logging.DEBUG,
    "info": logging.INFO,
    "warn": logging.WARNING,
    "warning": logging.WARNING,
    "error": logging.ERROR,
}

_handler: logging.Handler | None = None


def escape(value: object) -> str:
    """Render a value on one line, escaping newlines and other control characters."""
    text = str(value)
    if text.isprintable():
        return text
    return "".join(
        char
        if char.isprintable()
        else _ESCAPES.get(
            char, f"\\x{ord(char):02x}" if ord(char) < 256 else f"\\u{ord(char):04x}"
        )
        for char in text
    )


def record_fields(record: logging.LogRecord) -> dict[str, Any]:
    """The structured context attached to a record by :class:`Logger`."""
    fields = getattr(record, FIELDS_ATTR, None)
    if not isinstance(fields, dict):
        return {}
    return {str(key): value for key, value in cast(dict[Any, Any], fields).items()}


class Logger:
    """Light wrapper around Python's logging module for component-based logs."""

    def __init__(self, component: str = "mtg_card_bot") -> None:
        self.component = component
        self.logger = logging.getLogger(component)

    def debug(self, message: str, /, *, exc_info: bool = False, **kwargs: Any) -> None:
        """Log a debug message."""
        self._log(logging.DEBUG, message, exc_info, kwargs)

    def info(self, message: str, /, *, exc_info: bool = False, **kwargs: Any) -> None:
        """Log an info message."""
        self._log(logging.INFO, message, exc_info, kwargs)

    def warning(
        self, message: str, /, *, exc_info: bool = False, **kwargs: Any
    ) -> None:
        """Log a warning message."""
        self._log(logging.WARNING, message, exc_info, kwargs)

    def error(self, message: str, /, *, exc_info: bool = False, **kwargs: Any) -> None:
        """Log an error message."""
        self._log(logging.ERROR, message, exc_info, kwargs)

    def _log(
        self, level: int, message: str, exc_info: bool, fields: dict[str, Any]
    ) -> None:
        # stacklevel points the record's file and line at the caller.
        self.logger.log(
            level,
            message,
            exc_info=exc_info,
            extra={FIELDS_ATTR: fields},
            stacklevel=3,
        )


class PlainFormatter(logging.Formatter):
    """``time [LEVEL] [component] message key=value ...`` on one line.

    Tracebacks follow on their own lines, as in the standard formatter.
    """

    def __init__(self) -> None:
        super().__init__()

    def format(self, record: logging.LogRecord) -> str:
        line = (
            f"{self.formatTime(record, self.datefmt)} [{record.levelname}] "
            f"[{record.name}] {escape(record.getMessage())}"
        )
        context = " ".join(
            f"{escape(key)}={escape(value)}"
            for key, value in record_fields(record).items()
        )
        if context:
            line = f"{line} {context}"
        if record.exc_info:
            line = f"{line}\n{self.formatException(record.exc_info)}"
        if record.stack_info:
            line = f"{line}\n{self.formatStack(record.stack_info)}"
        return line


class JsonFormatter(logging.Formatter):
    """One JSON object per record, with context as top-level fields."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": self.formatTime(record, self.datefmt),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        for key, value in record_fields(record).items():
            payload[f"field_{key}" if key in _RESERVED_KEYS else key] = value
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        if record.stack_info:
            payload["stack"] = self.formatStack(record.stack_info)
        return json.dumps(payload, default=str, ensure_ascii=False)


def initialize_logger(
    level: str = "info", json_format: bool = False, *, stream: TextIO | None = None
) -> None:
    """Send all logs to stdout (or ``stream``) at ``level`` as plain text or JSON.

    Calling it again replaces the handler it installed earlier, leaving any
    other handlers on the root logger alone.
    """
    global _handler

    root = logging.getLogger()
    if _handler is not None:
        root.removeHandler(_handler)
    handler = logging.StreamHandler(stream or sys.stdout)
    handler.setFormatter(JsonFormatter() if json_format else PlainFormatter())
    root.addHandler(handler)
    root.setLevel(LEVELS.get(level.lower(), logging.INFO))
    _handler = handler


def with_component(component: str) -> Logger:
    """Return a logger with a component field."""
    return Logger(component)
