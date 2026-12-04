"""Pass marks a strategy must meet on walk-forward (out-of-sample) results.

These numbers are written down BEFORE any strategy is backtested, so the test
cannot be bent to fit the results. They mirror docs/research/pass-marks.md;
change both together, in a separate commit, and never after seeing results for
the strategy being judged.
"""

from __future__ import annotations

from dataclasses import dataclass

from .metrics import Metrics


@dataclass(frozen=True)
class PassMarks:
    min_trades: int = 100                 # enough trades to mean something
    min_expectancy_r: float = 0.15        # average trade, after costs, in R
    min_expectancy_r_ex_top5: float = 0.05  # still positive without the 5 best trades
    min_profit_factor: float = 1.3
    max_drawdown: float = 0.15            # of account equity, peak to trough
    min_sharpe: float = 0.7
    min_positive_year_share: float = 0.6  # e.g. 3 of 5 test years


@dataclass(frozen=True)
class Mark:
    name: str
    passed: bool
    detail: str


def judge(m: Metrics, marks: PassMarks | None = None) -> list[Mark]:
    pm = marks or PassMarks()
    years = list(m.yearly_returns.values())
    positive = sum(1 for r in years if r > 0)
    share = positive / len(years) if years else 0.0
    return [
        Mark("trades", m.trades >= pm.min_trades, f"{m.trades} (min {pm.min_trades})"),
        Mark("expectancy", m.expectancy_r >= pm.min_expectancy_r,
             f"{m.expectancy_r:+.3f}R (min {pm.min_expectancy_r:+.2f}R)"),
        Mark("expectancy_without_top5", m.expectancy_r_ex_top5 >= pm.min_expectancy_r_ex_top5,
             f"{m.expectancy_r_ex_top5:+.3f}R (min {pm.min_expectancy_r_ex_top5:+.2f}R)"),
        Mark("profit_factor", m.profit_factor >= pm.min_profit_factor,
             f"{m.profit_factor:.2f} (min {pm.min_profit_factor})"),
        Mark("max_drawdown", m.max_drawdown <= pm.max_drawdown,
             f"{m.max_drawdown:.1%} (max {pm.max_drawdown:.0%})"),
        Mark("sharpe", m.sharpe >= pm.min_sharpe, f"{m.sharpe:.2f} (min {pm.min_sharpe})"),
        Mark("positive_years", share >= pm.min_positive_year_share,
             f"{positive} of {len(years)} years positive (min {pm.min_positive_year_share:.0%})"),
    ]


def passed(marks: list[Mark]) -> bool:
    return all(mark.passed for mark in marks)
