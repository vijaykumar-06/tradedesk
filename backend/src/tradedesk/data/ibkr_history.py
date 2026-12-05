"""Historical bars from Interactive Brokers (raw TRADES prices, regular hours only).

These are the prices orders are planned from. IBKR's pacing rules allow about
60 historical requests per 10 minutes, so requests go through a rate limiter
and results are cached in the BarStore by the caller.

Timestamps: daily bars get the 16:00 New York close; hourly bars get the time
the bar ended (next whole hour, capped at the session close), so a backtest
can never see a bar before it was complete.
"""

from __future__ import annotations

import math
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

from tradedesk.brokers.ibkr.session import Session
from tradedesk.core.clock import NEW_YORK, Clock
from tradedesk.domain.models import Bar

from .calendar import UsEquityCalendar
from .sources import DAILY, HOURLY, SOURCE_IBKR, MarketDataError, RateLimiter

BAR_SIZE = {DAILY: "1 day", HOURLY: "1 hour"}
HOURLY_CHUNK_DAYS = 30  # IBKR serves at most about a month of hourly bars per request


def _decimal(v: float) -> Decimal:
    return Decimal(str(v))


class IbkrHistory:
    name = SOURCE_IBKR

    def __init__(self, session: Session, calendar: UsEquityCalendar | None = None,
                 clock: Clock | None = None, limiter: RateLimiter | None = None) -> None:
        self._session = session
        self._ib = session.ib
        self._calendar = calendar or UsEquityCalendar()
        self._clock = clock or Clock()
        self._limiter = limiter or RateLimiter(max_requests=55, window=600, min_interval=1.0,
                                               max_wait=600)
        # contract lookups are not historical requests; IBKR's general limit is ~50 messages/s
        self._lookup_limiter = RateLimiter(max_requests=20, window=1, max_wait=5)
        self._contracts: dict[str, Any] = {}

    def bars(self, symbol: str, interval: str, start: date, end: date) -> list[Bar]:
        if interval not in BAR_SIZE:
            raise MarketDataError(f"Unsupported interval {interval!r}")
        if not self._ib.isConnected():
            raise MarketDataError("IBKR is not connected (is IB Gateway running?)")
        contract = self._contract(symbol)
        if interval == DAILY:
            chunks = [(start, end)]
        else:
            chunks, chunk_end = [], end
            while chunk_end >= start:
                chunk_start = max(start, chunk_end - timedelta(days=HOURLY_CHUNK_DAYS - 1))
                chunks.append((chunk_start, chunk_end))
                chunk_end = chunk_start - timedelta(days=1)

        by_ts: dict[datetime, Bar] = {}
        for chunk_start, chunk_end in chunks:
            for raw in self._request(contract, interval, chunk_start, chunk_end):
                bar = self._to_bar(symbol, interval, raw)
                day = bar.ts.astimezone(NEW_YORK).date()
                if start <= day <= end:
                    by_ts[bar.ts] = bar
        return [by_ts[ts] for ts in sorted(by_ts)]

    def _contract(self, symbol: str) -> Any:
        symbol = symbol.upper()
        if symbol not in self._contracts:
            from ib_async import Stock  # optional dependency

            self._lookup_limiter.acquire()
            qualified = self._session.run(
                lambda: self._ib.qualifyContractsAsync(Stock(symbol, "SMART", "USD")))
            if not qualified or qualified[0] is None:
                raise MarketDataError(f"IBKR does not recognise {symbol} as a US stock")
            self._contracts[symbol] = qualified[0]
        return self._contracts[symbol]

    def _request(self, contract: Any, interval: str, start: date, end: date) -> list[Any]:
        days = (end - start).days + 1
        duration = f"{days} D" if days <= 365 else f"{math.ceil(days / 365)} Y"
        end_at = datetime.combine(end + timedelta(days=1), time(0), tzinfo=NEW_YORK).astimezone(UTC)
        end_param: datetime | str = "" if end_at >= self._clock.now() else end_at
        self._limiter.acquire()
        try:
            return list(self._session.run(lambda: self._ib.reqHistoricalDataAsync(
                contract, end_param, duration, BAR_SIZE[interval], "TRADES", True,
                formatDate=2, timeout=120), timeout=150) or [])
        except MarketDataError:
            raise
        except Exception as exc:
            raise MarketDataError(f"IBKR historical request failed: {exc}") from exc

    def _to_bar(self, symbol: str, interval: str, raw: Any) -> Bar:
        if interval == DAILY:
            day = raw.date if not isinstance(raw.date, datetime) else raw.date.date()
            ts = self._calendar.session_close(day)
        else:
            began = raw.date if raw.date.tzinfo else raw.date.replace(tzinfo=UTC)
            hour_end = began.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
            close = self._calendar.session_close(began.astimezone(NEW_YORK).date())
            ts = min(hour_end, close).astimezone(UTC)
        return Bar(symbol=symbol.upper(), ts=ts, open=_decimal(raw.open), high=_decimal(raw.high),
                   low=_decimal(raw.low), close=_decimal(raw.close), volume=int(raw.volume),
                   interval=interval, source=SOURCE_IBKR)
