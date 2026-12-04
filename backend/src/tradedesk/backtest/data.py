"""Load stored bars for a backtest and drop symbols that fail the quality checks."""

from __future__ import annotations

from dataclasses import dataclass, field

from tradedesk.data.calendar import UsEquityCalendar
from tradedesk.data.quality import QualityReport, check_bars
from tradedesk.data.store import BarStore
from tradedesk.domain.models import Bar


@dataclass
class Universe:
    bars: dict[str, list[Bar]] = field(default_factory=dict)
    missing: list[str] = field(default_factory=list)
    rejected: dict[str, QualityReport] = field(default_factory=dict)


def load_universe(store: BarStore, symbols: list[str], source: str = "ibkr",
                  interval: str = "1d", calendar: UsEquityCalendar | None = None) -> Universe:
    calendar = calendar or UsEquityCalendar()
    out = Universe()
    for symbol in dict.fromkeys(s.upper() for s in symbols):
        bars = store.read(symbol, interval, source)
        if not bars:
            out.missing.append(symbol)
            continue
        report = check_bars(symbol, interval, bars, calendar)
        if not report.ok:
            out.rejected[symbol] = report
            continue
        out.bars[symbol] = bars
    return out
