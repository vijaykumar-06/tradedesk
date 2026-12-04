"""Data-quality checks. A symbol with issues is skipped by the scanner that evening."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta

from tradedesk.domain.models import Bar

from .calendar import UsEquityCalendar, session_date
from .sources import DAILY


@dataclass(frozen=True)
class QualityIssue:
    kind: str  # bad_ohlc | bad_price | bad_volume | duplicate | missing_day | non_trading_day | not_utc
    day: date | None
    message: str


@dataclass
class QualityReport:
    symbol: str
    interval: str
    bars: int
    issues: list[QualityIssue] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.issues

    def summary(self, limit: int = 5) -> str:
        if self.bars == 0 and self.ok:
            return f"{self.symbol} {self.interval}: no bars stored"
        if self.ok:
            return f"{self.symbol} {self.interval}: {self.bars} bars OK"
        shown = "; ".join(f"{i.day} {i.message}" for i in self.issues[:limit])
        more = f" (+{len(self.issues) - limit} more)" if len(self.issues) > limit else ""
        return f"{self.symbol} {self.interval}: {len(self.issues)} issue(s): {shown}{more}"


def check_bars(symbol: str, interval: str, bars: list[Bar], calendar: UsEquityCalendar,
               start: date | None = None, end: date | None = None) -> QualityReport:
    """Check price sanity on every bar; for daily bars also check for gaps.

    The gap check covers [start, end], defaulting to the first and last bar.
    """
    report = QualityReport(symbol, interval, len(bars))
    add = report.issues.append
    seen: set = set()
    days: set[date] = set()
    for b in bars:
        day = session_date(b.ts)
        days.add(day)
        if b.ts.utcoffset() != timedelta(0):
            add(QualityIssue("not_utc", day, f"timestamp {b.ts.isoformat()} is not UTC"))
        if min(b.open, b.high, b.low, b.close) <= 0:
            add(QualityIssue("bad_price", day, "price <= 0"))
        if b.high < max(b.open, b.close) or b.low > min(b.open, b.close) or b.low > b.high:
            add(QualityIssue("bad_ohlc", day,
                             f"inconsistent OHLC o={b.open} h={b.high} l={b.low} c={b.close}"))
        if b.volume < 0:
            add(QualityIssue("bad_volume", day, f"volume {b.volume} < 0"))
        key = day if interval == DAILY else b.ts
        if key in seen:
            add(QualityIssue("duplicate", day, f"duplicate bar at {b.ts.isoformat()}"))
        seen.add(key)
        if not calendar.is_trading_day(day):
            add(QualityIssue("non_trading_day", day, "bar on a non-trading day"))

    if interval == DAILY and (bars or (start and end)):
        first = start or min(days)
        last = end or max(days)
        for day in calendar.trading_days(first, last):
            if day not in days:
                add(QualityIssue("missing_day", day, "no bar for trading day"))
    report.issues.sort(key=lambda i: (i.day or date.min, i.kind))
    return report
