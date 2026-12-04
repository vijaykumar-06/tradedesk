"""Performance metrics for a backtest and a buy-and-hold benchmark."""

from __future__ import annotations

import itertools
import math
from dataclasses import asdict, dataclass, field
from datetime import date
from decimal import Decimal

from tradedesk.data.calendar import session_date
from tradedesk.domain.models import Bar

from .engine import Trade

TRADING_DAYS = 252


@dataclass
class Metrics:
    start: date | None
    end: date | None
    start_equity: float
    end_equity: float
    total_return: float      # 0.12 = +12%
    cagr: float
    max_drawdown: float      # 0.08 = -8% peak to trough
    sharpe: float            # daily returns, annualised, risk-free 0
    trades: int = 0
    win_rate: float = 0.0
    expectancy_r: float = 0.0        # average R multiple per trade, after costs
    expectancy_r_ex_top5: float = 0.0  # same without the 5 best trades
    profit_factor: float = 0.0
    avg_hold_days: float = 0.0
    exposure: float = 0.0            # share of sessions with at least one position
    commissions: float = 0.0
    exits: dict[str, int] = field(default_factory=dict)
    yearly_returns: dict[int, float] = field(default_factory=dict)

    def as_dict(self) -> dict:
        return asdict(self)


def equity_metrics(equity: list[tuple[date, Decimal]]) -> dict:
    if len(equity) < 2:
        value = float(equity[0][1]) if equity else 0.0
        return dict(start=equity[0][0] if equity else None, end=equity[-1][0] if equity else None,
                    start_equity=value, end_equity=value, total_return=0.0, cagr=0.0,
                    max_drawdown=0.0, sharpe=0.0, yearly_returns={})
    values = [float(v) for _, v in equity]
    first, last = values[0], values[-1]
    years = max((equity[-1][0] - equity[0][0]).days / 365.25, 1 / 365.25)
    total = last / first - 1
    cagr = (last / first) ** (1 / years) - 1 if last > 0 else -1.0

    peak, max_dd = values[0], 0.0
    for v in values:
        peak = max(peak, v)
        max_dd = max(max_dd, 1 - v / peak)

    rets = [b / a - 1 for a, b in itertools.pairwise(values) if a > 0]
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / max(len(rets) - 1, 1)
    sharpe = mean / math.sqrt(var) * math.sqrt(TRADING_DAYS) if var > 0 else 0.0

    yearly: dict[int, float] = {}
    year_start: dict[int, float] = {}
    prev = values[0]
    for (d, _), v in zip(equity, values, strict=False):
        year_start.setdefault(d.year, prev)  # the previous close is the year's base
        yearly[d.year] = v / year_start[d.year] - 1
        prev = v
    return dict(start=equity[0][0], end=equity[-1][0], start_equity=first, end_equity=last,
                total_return=total, cagr=cagr, max_drawdown=max_dd, sharpe=sharpe,
                yearly_returns={y: round(r, 4) for y, r in yearly.items()})


def compute_metrics(trades: list[Trade], equity: list[tuple[date, Decimal]]) -> Metrics:
    m = Metrics(**equity_metrics(equity))
    if not trades:
        return m
    rs = [float(t.r_multiple) for t in trades]
    wins = [float(t.pnl) for t in trades if t.pnl > 0]
    losses = [-float(t.pnl) for t in trades if t.pnl <= 0]
    top5 = sorted(rs, reverse=True)[5:]
    m.trades = len(trades)
    m.win_rate = len(wins) / len(trades)
    m.expectancy_r = sum(rs) / len(rs)
    m.expectancy_r_ex_top5 = sum(top5) / len(top5) if top5 else 0.0
    m.profit_factor = sum(wins) / sum(losses) if sum(losses) > 0 else math.inf
    m.avg_hold_days = sum(t.hold_days for t in trades) / len(trades)
    m.commissions = float(sum(t.commission for t in trades))
    exits: dict[str, int] = {}
    for t in trades:
        exits[t.exit_reason] = exits.get(t.exit_reason, 0) + 1
    m.exits = exits
    if len(equity) > 0:
        held_days: set[date] = set()
        days = [d for d, _ in equity]
        for t in trades:
            held_days.update(d for d in days if t.entry_day <= d <= t.exit_day)
        m.exposure = len(held_days) / len(days)
    return m


def buy_and_hold(bars: list[Bar], start: date, end: date, cash: Decimal = Decimal("10000")) -> Metrics:
    """Benchmark: all cash into one symbol at the first close, held to the last."""
    window = [b for b in sorted(bars, key=lambda b: b.ts) if start <= session_date(b.ts) <= end]
    if not window:
        return Metrics(**equity_metrics([]))
    shares = cash / window[0].close
    return Metrics(**equity_metrics([(session_date(b.ts), shares * b.close) for b in window]))
