"""Main entry point for the MTG Card Bot."""

from __future__ import annotations

import asyncio
import signal
import sys
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from types import FrameType
from typing import Protocol

from . import __version__, config, logging
from .bot import MTGCardBot

SHUTDOWN_SIGNALS = (signal.SIGINT, signal.SIGTERM)
# How long a closed client may take to finish its start() task.
CLOSE_TIMEOUT = 10.0


class Runnable(Protocol):
    async def start(self) -> None: ...

    async def close(self) -> None: ...


def install_signal_handlers(
    loop: asyncio.AbstractEventLoop, callback: Callable[[int], None]
) -> Callable[[], None]:
    """Run ``callback(signum)`` on the event loop for SIGINT and SIGTERM.

    ``loop.add_signal_handler`` runs the callback as an ordinary loop callback,
    so it may touch asyncio objects and log safely. Where the loop does not
    support it (Windows), a plain signal handler hands the signal over to the
    loop thread with ``call_soon_threadsafe``. Returns a function that restores
    the previous handlers.
    """
    loop_handled: list[signal.Signals] = []
    previous: dict[signal.Signals, object] = {}

    def forward(signum: int, frame: FrameType | None) -> None:
        loop.call_soon_threadsafe(callback, signum)

    for sig in SHUTDOWN_SIGNALS:
        try:
            loop.add_signal_handler(sig, callback, int(sig))
        except (NotImplementedError, RuntimeError):
            previous[sig] = signal.signal(sig, forward)
        else:
            loop_handled.append(sig)

    def uninstall() -> None:
        for sig in loop_handled:
            loop.remove_signal_handler(sig)
        for sig, handler in previous.items():
            signal.signal(sig, handler)  # type: ignore[arg-type]

    return uninstall


async def run_until_shutdown(
    bot: Runnable, shutdown_event: asyncio.Event, logger: logging.Logger
) -> int:
    """Run the bot until it stops or a shutdown is requested; return an exit code.

    On shutdown the Discord client is closed first, so discord.py ends its
    gateway session cleanly and ``start()`` returns on its own; the task is only
    cancelled if it does not finish within ``CLOSE_TIMEOUT``.
    """
    bot_task = asyncio.create_task(bot.start(), name="mtg-card-bot")
    stop_task = asyncio.create_task(shutdown_event.wait(), name="shutdown-request")
    try:
        await asyncio.wait({bot_task, stop_task}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        stop_task.cancel()
        with suppress(asyncio.CancelledError):
            await stop_task
        logger.info("Shutting down MTG Card bot")
        try:
            await bot.close()
        except Exception as e:
            logger.warning("Error while closing the Discord client", error=str(e))
        if not bot_task.done():
            finished, _ = await asyncio.wait({bot_task}, timeout=CLOSE_TIMEOUT)
            if not finished:
                logger.warning("Discord client did not stop in time; cancelling")
                bot_task.cancel()
                with suppress(asyncio.CancelledError, Exception):
                    await bot_task

    if bot_task.cancelled():
        return 0
    error = bot_task.exception()
    if error is not None:
        logger.error("MTG Card bot failed", error=str(error) or type(error).__name__)
        return 1
    return 0


async def async_main(env_file: Path = Path(".env")) -> int:
    """Load configuration, run the bot, and return the process exit code."""
    if env_file.exists():
        config.load_env_file(env_file)

    try:
        cfg = config.load_config()
        cfg.validate_config()
    except ValueError as e:
        print(f"Invalid configuration: {e}", file=sys.stderr)
        return 1

    logging.initialize_logger(cfg.log_level, cfg.json_logging)
    logger = logging.with_component("main")
    logger.info("Starting MTG Card Bot", version=__version__)

    shutdown_event = asyncio.Event()

    def request_shutdown(signum: int) -> None:
        logger.info("Received shutdown signal", signal=signal.Signals(signum).name)
        shutdown_event.set()

    uninstall = install_signal_handlers(asyncio.get_running_loop(), request_shutdown)
    try:
        return await run_until_shutdown(MTGCardBot(cfg), shutdown_event, logger)
    finally:
        uninstall()


def main() -> None:
    """Entry point for the MTG Card Bot console script."""
    sys.exit(asyncio.run(async_main()))


if __name__ == "__main__":
    main()
