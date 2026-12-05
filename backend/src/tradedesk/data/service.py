"""Keeps the local bar store up to date and checks what it fetched."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, timedelta

from tradedesk.core.clock import Clock
from tradedesk.domain.models import Bar

from .calendar import UsEquityCalendar, session_date
from .quality import QualityReport, check_bars
from .sources import DAILY, SOURCE_RESEARCH, BarSource, MarketDataError
from .store import BarStore

log = logging.getLogger(__name__)

DEFAULT_HISTORY_YEARS = {DAILY: 10, "1h": 1}
REFETCH_TRADING_DAYS = 5  # re-read the last few sessions to pick up late corrections


@dataclass
class UpdateResult:
    symbol: str
    interval: str
    source: str
    start: date | None
    end: date
    fetched: int
    written: int
    report: QualityReport | None
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.error is None and (self.report is None or self.report.ok)

    def summary(self) -> str:
        head = f"{self.symbol} {self.interval} [{self.source}]"
        if self.error:
            return f"{head}: FAILED - {self.error}"
        if self.start is None:
            return f"{head}: already up to date (to {self.end})"
        quality = self.report.summary() if self.report else "no bars"
        return (f"{head} {self.start}..{self.end}: fetched {self.fetched}, "
                f"saved {self.written} new/changed. {quality}")


class MarketDataService:
    def __init__(self, store: BarStore, sources: dict[str, BarSource],
                 calendar: UsEquityCalendar | None = None, clock: Clock | None = None) -> None:
        self.store = store
        self.sources = sources
        self.calendar = calendar or UsEquityCalendar()
        self.clock = clock or Clock()

    def update(self, symbol: str, interval: str = DAILY, source: str = "ibkr",
               start: date | None = None, end: date | None = None) -> UpdateResult:
        """Fetch what is missing for one symbol, check it, and save it.

        IBKR (raw) bars are fetched incrementally. Research bars are adjusted,
        so past prices change after every split or dividend: their whole range
        is re-fetched each time (one request per symbol).
        """
        symbol = symbol.upper()
        last_done = self.calendar.last_completed_session(self.clock.now())
        end = min(end or last_done, last_done)
        if source not in self.sources:
            return UpdateResult(symbol, interval, source, None, end, 0, 0, None,
                                error=f"source {source!r} is not configured")
        if start is None:
            try:
                start = self._resume_from(symbol, interval, source, end)
            except MarketDataError as exc:  # e.g. a symbol that can't be a file name
                return UpdateResult(symbol, interval, source, None, end, 0, 0, None, error=str(exc))
            if start is None:
                return UpdateResult(symbol, interval, source, None, end, 0, 0, None)
        if start > end:
            return UpdateResult(symbol, interval, source, None, end, 0, 0, None)

        try:
            bars = self.sources[source].bars(symbol, interval, start, end)
        except MarketDataError as exc:
            log.warning("market data %s %s %s: %s", source, symbol, interval, exc)
            return UpdateResult(symbol, interval, source, start, end, 0, 0, None, error=str(exc))

        complete = [b for b in bars if b.ts <= self.clock.now()]  # never store a bar still forming
        report = check_bars(symbol, interval, complete, self.calendar) if complete else None
        if report and not report.ok:
            log.warning("data quality: %s", report.summary())
        try:
            written = self.store.upsert(symbol, interval, source, complete)
        except MarketDataError as exc:
            return UpdateResult(symbol, interval, source, start, end, len(complete), 0, report,
                                error=str(exc))
        return UpdateResult(symbol, interval, source, start, end, len(complete), written, report)

    def _resume_from(self, symbol: str, interval: str, source: str, end: date) -> date | None:
        years = DEFAULT_HISTORY_YEARS.get(interval, 1)
        default_start = end - timedelta(days=365 * years)
        existing = self.store.read(symbol, interval, source)
        if not existing:
            return default_start
        last_day = session_date(existing[-1].ts)
        if last_day >= end:
            return None
        if source == SOURCE_RESEARCH:
            return session_date(existing[0].ts)
        resume = last_day
        for _ in range(REFETCH_TRADING_DAYS):
            resume = self.calendar.previous_trading_day(resume)
        return resume

    def bars(self, symbol: str, interval: str = DAILY, source: str = "ibkr",
             start: date | None = None, end: date | None = None) -> list[Bar]:
        return self.store.read(symbol, interval, source, start, end)

    def check(self, symbol: str, interval: str = DAILY, source: str = "ibkr",
              start: date | None = None, end: date | None = None) -> QualityReport:
        """Re-run the quality checks on what is stored."""
        bars = self.store.read(symbol, interval, source, start, end)
        return check_bars(symbol.upper(), interval, bars, self.calendar)
