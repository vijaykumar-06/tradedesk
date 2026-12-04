"""Market-data source interface, errors and a request rate limiter."""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable
from datetime import date
from typing import Protocol

from tradedesk.domain.models import Bar

DAILY = "1d"
HOURLY = "1h"
INTERVALS = (DAILY, HOURLY)

SOURCE_IBKR = "ibkr"          # raw prices from the broker; the only source usable for orders
SOURCE_RESEARCH = "research"  # adjusted history for backtests only


class MarketDataError(RuntimeError):
    """A source could not deliver data (not connected, bad symbol, quota, network)."""


class BarSource(Protocol):
    name: str

    def bars(self, symbol: str, interval: str, start: date, end: date) -> list[Bar]:
        """Bars whose New York session date is within [start, end], oldest first."""
        ...


class RateLimiter:
    """Sliding-window limiter: at most `max_requests` per `window` seconds.

    Waits when the window is full; raises instead if the wait would exceed
    `max_wait` seconds (e.g. a provider's hourly quota is used up).
    """

    def __init__(self, max_requests: int, window: float, min_interval: float = 0.0,
                 max_wait: float = 120.0, now: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self.max_requests, self.window = max_requests, window
        self.min_interval, self.max_wait = min_interval, max_wait
        self._now, self._sleep = now, sleep
        self._sent: deque[float] = deque()

    def acquire(self) -> None:
        now = self._now()
        while self._sent and now - self._sent[0] >= self.window:
            self._sent.popleft()
        wait = 0.0
        if len(self._sent) >= self.max_requests:
            wait = self._sent[0] + self.window - now
        if self._sent:
            wait = max(wait, self._sent[-1] + self.min_interval - now)
        if wait > self.max_wait:
            raise MarketDataError(f"Request limit reached; retry in {wait / 60:.0f} min")
        if wait > 0:
            self._sleep(wait)
            now += wait
        while self._sent and now - self._sent[0] >= self.window:
            self._sent.popleft()
        self._sent.append(now)
