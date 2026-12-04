"""Walk-forward testing: choose parameters on past data, judge them on the next period.

For each fold, every parameter set in the grid is backtested on the training
window and the best (by `objective`, with at least `min_trades`) is then run on
the following, unseen test window. Only test-window results count. Each test
window starts with the equity the previous one ended with; positions still open
at a window's end are closed at its last close.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from decimal import Decimal

from tradedesk.domain.models import Bar
from tradedesk.strategy.base import Strategy

from .engine import BacktestConfig, Backtester, BacktestResult, Trade
from .metrics import Metrics, compute_metrics


def _add_years(d: date, years: int) -> date:
    try:
        return d.replace(year=d.year + years)
    except ValueError:  # 29 February
        return d.replace(year=d.year + years, day=28)


def make_folds(start: date, end: date, train_years: int,
               test_years: int) -> list[tuple[date, date, date, date]]:
    """(train_start, train_end, test_start, test_end) windows; the last test window may be short."""
    folds, train_start = [], start
    while True:
        test_start = _add_years(train_start, train_years)
        if test_start > end:
            break
        test_end = min(_add_years(test_start, test_years) - timedelta(days=1), end)
        folds.append((train_start, test_start - timedelta(days=1), test_start, test_end))
        if test_end >= end:
            break
        train_start = _add_years(train_start, test_years)
    return folds


@dataclass
class Fold:
    train: tuple[date, date]
    test: tuple[date, date]
    params: dict
    train_score: float
    result: BacktestResult | None = None  # the test-window run
    test_metrics: Metrics | None = None


@dataclass
class WalkForwardResult:
    strategy: str
    folds: list[Fold] = field(default_factory=list)
    trades: list[Trade] = field(default_factory=list)
    equity: list[tuple[date, Decimal]] = field(default_factory=list)
    metrics: Metrics | None = None


def walk_forward(make_strategy: Callable[[dict], Strategy], grid: list[dict],
                 bars: dict[str, list[Bar]], base: BacktestConfig, *, train_years: int = 3,
                 test_years: int = 1, objective: str = "expectancy_r", min_trades: int = 20,
                 progress: Callable[[str], None] | None = None,
                 market: list[Bar] | None = None) -> WalkForwardResult:
    if not grid:
        raise ValueError("parameter grid is empty")
    name = getattr(make_strategy(grid[0]), "name", "strategy")
    out = WalkForwardResult(strategy=name)
    cash = base.starting_cash
    for train_start, train_end, test_start, test_end in make_folds(base.start, base.end,
                                                                   train_years, test_years):
        best_params, best_score = grid[0], -math.inf
        for params in grid:
            cfg = replace(base, start=train_start, end=train_end)
            res = Backtester(make_strategy(params), bars, cfg, market=market).run()
            m = compute_metrics(res.trades, res.equity)
            score = float(getattr(m, objective)) if m.trades >= min_trades else -math.inf
            if score > best_score:
                best_params, best_score = params, score
        cfg = replace(base, start=test_start, end=test_end, starting_cash=cash)
        test = Backtester(make_strategy(best_params), bars, cfg, market=market).run()
        fold = Fold((train_start, train_end), (test_start, test_end), best_params, best_score)
        fold.result, fold.test_metrics = test, compute_metrics(test.trades, test.equity)
        out.folds.append(fold)
        out.trades.extend(test.trades)
        out.equity.extend(test.equity)
        if test.equity:
            cash = test.equity[-1][1]
        if progress:
            progress(f"fold test {test_start}..{test_end}: params {best_params}, "
                     f"{len(test.trades)} trades, equity {cash}")
    out.metrics = compute_metrics(out.trades, out.equity)
    return out
