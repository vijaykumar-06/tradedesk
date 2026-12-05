"""Load stored bars for a backtest and drop symbols that fail the quality checks."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal

import pyarrow.parquet as pq

from tradedesk.data.calendar import UsEquityCalendar
from tradedesk.data.quality import QualityReport, check_bars
from tradedesk.data.store import BarStore
from tradedesk.domain.models import Bar


@dataclass(frozen=True, slots=True)
class LiteBar:
    """Read-only bar for backtests: same fields as Bar, about a tenth of the memory.

    Thousands of symbols x ten years is millions of bars; full pydantic Bars
    would need over 10 GB. Prices stay Decimal (AGENTS.md rule 4); equal
    prices and timestamps share one object.
    """

    symbol: str
    ts: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: int
    interval: str = "1d"
    source: str = "ibkr"


_TS: dict[datetime, datetime] = {}
_PRICES: dict[Decimal, Decimal] = {}  # shared across symbols: cent prices repeat a lot


def read_lite(store: BarStore, symbol: str, interval: str = "1d", source: str = "ibkr") -> list[LiteBar]:
    path = store.path(symbol, interval, source)
    if not path.exists():
        return []
    t = pq.read_table(path, columns=["ts", "open", "high", "low", "close", "volume"])
    cols = {name: t.column(name).to_pylist() for name in t.column_names}
    sym = symbol.upper()
    price = _PRICES.setdefault

    return [LiteBar(sym, _TS.setdefault(ts, ts), price(o, o), price(h, h), price(lo, lo), price(c, c), vol,
                    interval, source)
            for ts, o, h, lo, c, vol in zip(cols["ts"], cols["open"], cols["high"], cols["low"],
                                           cols["close"], cols["volume"], strict=True)]


@dataclass
class Universe:
    bars: dict[str, list[Bar] | list[LiteBar]] = field(default_factory=dict)
    missing: list[str] = field(default_factory=list)
    rejected: dict[str, QualityReport] = field(default_factory=dict)
    tolerated: dict[str, QualityReport] = field(default_factory=dict)  # a few missing days only


def load_universe(store: BarStore, symbols: list[str], source: str = "ibkr",
                  interval: str = "1d", calendar: UsEquityCalendar | None = None,
                  max_missing_days: int = 3) -> Universe:
    """Stored bars per symbol. A symbol is dropped for any bad bar, or for more than
    `max_missing_days` missing sessions (e.g. AVGO has no IBKR bar on 2018-04-05, the
    day Broadcom re-domiciled; the backtester simply skips that day for it)."""
    calendar = calendar or UsEquityCalendar()
    out = Universe()
    for symbol in dict.fromkeys(s.upper() for s in symbols):
        bars = read_lite(store, symbol, interval, source)
        if not bars:
            out.missing.append(symbol)
            continue
        report = check_bars(symbol, interval, bars, calendar)
        if not report.ok:
            only_gaps = all(i.kind == "missing_day" for i in report.issues)
            if not only_gaps or len(report.issues) > max_missing_days:
                out.rejected[symbol] = report
                continue
            out.tolerated[symbol] = report
        out.bars[symbol] = bars
    return out
