import asyncio
import signal
from pathlib import Path
from typing import Any

import pytest

from mtg_card_bot import __main__ as entry
from mtg_card_bot import logging


class FakeLoop:
    def __init__(self, *, supported: bool = True) -> None:
        self.supported = supported
        self.handlers: dict[int, tuple[Any, tuple[Any, ...]]] = {}
        self.removed: list[int] = []
        self.threadsafe: list[tuple[Any, tuple[Any, ...]]] = []

    def add_signal_handler(self, sig: int, callback: Any, *args: Any) -> None:
        if not self.supported:
            raise NotImplementedError
        self.handlers[sig] = (callback, args)

    def remove_signal_handler(self, sig: int) -> bool:
        self.removed.append(sig)
        return True

    def call_soon_threadsafe(self, callback: Any, *args: Any) -> None:
        self.threadsafe.append((callback, args))


class FakeBot:
    """Stands in for MTGCardBot: start() runs until close() is called."""

    def __init__(self, *, fail: Exception | None = None, hang: bool = False) -> None:
        self.fail = fail
        self.hang = hang
        self.closed = asyncio.Event()
        self.events: list[str] = []

    async def start(self) -> None:
        self.events.append("start")
        if self.fail is not None:
            raise self.fail
        if self.hang:
            await asyncio.Event().wait()
        await self.closed.wait()
        self.events.append("start returned")

    async def close(self) -> None:
        self.events.append("close")
        self.closed.set()


def test_signal_handlers_run_on_the_event_loop() -> None:
    loop = FakeLoop()
    received: list[int] = []

    uninstall = entry.install_signal_handlers(loop, received.append)  # type: ignore[arg-type]

    assert set(loop.handlers) == {signal.SIGINT, signal.SIGTERM}
    callback, args = loop.handlers[signal.SIGTERM]
    callback(*args)
    assert received == [int(signal.SIGTERM)]
    uninstall()
    assert set(loop.removed) == {signal.SIGINT, signal.SIGTERM}


def test_signal_handlers_fall_back_to_threadsafe_handoff() -> None:
    loop = FakeLoop(supported=False)
    previous = signal.getsignal(signal.SIGTERM)
    received: list[int] = []

    uninstall = entry.install_signal_handlers(loop, received.append)  # type: ignore[arg-type]
    try:
        handler = signal.getsignal(signal.SIGTERM)
        assert callable(handler)
        handler(signal.SIGTERM, None)
        # The handler only schedules the callback; it never runs it directly.
        assert received == []
        assert loop.threadsafe == [(received.append, (signal.SIGTERM,))]
    finally:
        uninstall()

    assert signal.getsignal(signal.SIGTERM) == previous


async def test_shutdown_closes_the_client_before_start_finishes() -> None:
    bot = FakeBot()
    shutdown = asyncio.Event()
    asyncio.get_running_loop().call_later(0.01, shutdown.set)

    code = await entry.run_until_shutdown(bot, shutdown, logging.with_component("t"))

    assert code == 0
    assert bot.events == ["start", "close", "start returned"]


async def test_bot_failure_returns_an_error_code() -> None:
    bot = FakeBot(fail=RuntimeError("bad token"))

    code = await entry.run_until_shutdown(
        bot, asyncio.Event(), logging.with_component("t")
    )

    assert code == 1
    assert bot.events == ["start", "close"]


async def test_hung_client_is_cancelled_after_the_close_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(entry, "CLOSE_TIMEOUT", 0.01)
    bot = FakeBot(hang=True)
    shutdown = asyncio.Event()
    shutdown.set()

    code = await entry.run_until_shutdown(bot, shutdown, logging.with_component("t"))

    assert code == 0
    assert bot.events == ["start", "close"]


async def test_invalid_configuration_exits_with_an_error(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("MTG_DISCORD_TOKEN", raising=False)

    code = await entry.async_main(tmp_path / "missing.env")

    assert code == 1
    assert "MTG_DISCORD_TOKEN is required" in capsys.readouterr().err


async def test_async_main_runs_the_bot_until_it_stops(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("MTG_DISCORD_TOKEN=file-token\n", encoding="utf-8")
    monkeypatch.delenv("MTG_DISCORD_TOKEN", raising=False)
    created: list[Any] = []

    class StoppingBot(FakeBot):
        def __init__(self, cfg: Any) -> None:
            super().__init__()
            self.cfg = cfg
            created.append(self)

        async def start(self) -> None:
            self.events.append("start")

    monkeypatch.setattr(entry, "MTGCardBot", StoppingBot)

    code = await entry.async_main(env_file)

    assert code == 0
    assert created[0].cfg.discord_token == "file-token"
    assert created[0].events == ["start", "close"]
    monkeypatch.delenv("MTG_DISCORD_TOKEN", raising=False)


def test_main_exits_with_the_async_main_code(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_main() -> int:
        return 3

    monkeypatch.setattr(entry, "async_main", fake_main)

    with pytest.raises(SystemExit) as exc_info:
        entry.main()

    assert exc_info.value.code == 3
