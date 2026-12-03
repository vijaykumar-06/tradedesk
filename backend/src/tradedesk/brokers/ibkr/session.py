"""Runs ib_async on its own event-loop thread.

ib_async is asyncio-based; the API serves requests from worker threads. All
IB calls therefore go through `session.run(fn)`, which executes `fn` on the IB
loop thread (awaiting it if it returns a coroutine) and waits for the result.
IB events (fills, status changes) fire on that thread too.
"""

from __future__ import annotations

import asyncio
import inspect
import threading
from collections.abc import Callable
from typing import Any, Protocol

from tradedesk.execution.broker import BrokerError


class Session(Protocol):
    ib: Any

    def run(self, fn: Callable[[], Any], timeout: float = 15) -> Any: ...


class IbkrSession:
    def __init__(self, ib: Any | None = None) -> None:
        if ib is None:
            from ib_async import IB  # imported lazily: optional dependency

            ib = IB()
        self.ib = ib
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._run_loop, name="ibkr-loop", daemon=True)
        self._thread.start()

    def _run_loop(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._loop.run_forever()

    def run(self, fn: Callable[[], Any], timeout: float = 15) -> Any:
        async def call() -> Any:
            result = fn()
            if inspect.isawaitable(result):
                result = await result
            return result

        future = asyncio.run_coroutine_threadsafe(call(), self._loop)
        try:
            return future.result(timeout)
        except TimeoutError as exc:
            future.cancel()
            raise BrokerError("IBKR call timed out") from exc

    def close(self) -> None:
        try:
            self.run(self.ib.disconnect, timeout=5)
        finally:
            self._loop.call_soon_threadsafe(self._loop.stop)


class InlineSession:
    """Runs calls directly on the caller's thread. Used by tests with a fake IB."""

    def __init__(self, ib: Any) -> None:
        self.ib = ib
        self._loop = asyncio.new_event_loop()

    def run(self, fn: Callable[[], Any], timeout: float = 15) -> Any:
        result = fn()
        if inspect.isawaitable(result):
            result = self._loop.run_until_complete(result)
        return result
