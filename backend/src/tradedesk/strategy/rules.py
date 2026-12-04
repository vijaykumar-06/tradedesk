"""The first two swing rule sets. Both are long-only, daily, and leave sizing to the risk engine.

Prices are rounded to whole cents in the safe direction: stops down, targets up,
so the reward/risk the rule intends is never rounded below what it asked for.
"""

from __future__ import annotations

from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal

from tradedesk.domain.models import TradePlan

from . import StrategySpec, register
from .base import BarView, Signal
from .indicators import atr, average_volume, highest_high, rsi, sma

CENT = Decimal("0.01")


def _plan(symbol: str, entry: Decimal, stop_distance: Decimal, reward_risk: Decimal,
          strategy: str, rationale: str) -> TradePlan | None:
    entry = entry.quantize(CENT)
    stop = (entry - stop_distance).quantize(CENT, ROUND_FLOOR)
    if stop <= 0 or stop >= entry:
        return None
    target = (entry + (entry - stop) * reward_risk).quantize(CENT, ROUND_CEILING)
    return TradePlan(symbol=symbol, entry=entry, stop=stop, target=target, strategy=strategy,
                     rationale=rationale)


class TrendPullback:
    """Buy a short, sharp dip inside a long-term uptrend.

    Filter: close above its 200-day average. Trigger: 2-day RSI at or below
    `rsi_max` (an oversold dip). Entry: limit at the signal day's close for the
    next session. Stop `stop_atr` x ATR(14) below; target 2R. Deeper dips
    score higher.
    """

    name = "trend_pullback"
    warmup = 201

    def __init__(self, params: dict) -> None:
        self.params = dict(params)
        self.rsi_max = Decimal(str(params["rsi_max"]))
        self.stop_atr = Decimal(str(params["stop_atr"]))

    def scan(self, symbol: str, bars: BarView) -> Signal | None:
        trend, r2, a = sma(bars, 200), rsi(bars, 2), atr(bars, 14)
        if trend is None or r2 is None or not a:
            return None
        close = bars[-1].close
        if close <= trend or r2 > self.rsi_max:
            return None
        plan = _plan(symbol, close, self.stop_atr * a, Decimal(2), self.name,
                     f"uptrend (close {close} > SMA200 {trend:.2f}), RSI(2) {r2:.1f} <= {self.rsi_max}")
        return Signal(plan, float(self.rsi_max - r2)) if plan else None


class Breakout:
    """Buy a stock closing at a new N-day high on heavy volume, in an uptrend.

    Filter: close above the 200-day average and the 50-day above the 200-day.
    Trigger: close above the highest high of the previous `lookback` sessions,
    with volume at least 1.5x its 50-day average. Entry: limit a quarter ATR
    above the close (fills at the open unless the stock gaps well up). Stop
    2 x ATR(14) below; target `reward_risk` R. Stronger volume scores higher.
    """

    name = "breakout"
    warmup = 201

    def __init__(self, params: dict) -> None:
        self.params = dict(params)
        self.lookback = int(params["lookback"])
        self.reward_risk = Decimal(str(params["reward_risk"]))

    def scan(self, symbol: str, bars: BarView) -> Signal | None:
        slow, fast, a = sma(bars, 200), sma(bars, 50), atr(bars, 14)
        prior_high = highest_high(bars, self.lookback, skip_last=1)
        avg_vol = average_volume(bars, 50)
        if None in (slow, fast, prior_high) or not a or not avg_vol:
            return None
        last = bars[-1]
        vol_ratio = last.volume / avg_vol
        if not (last.close > slow and fast > slow and last.close > prior_high and vol_ratio >= 1.5):
            return None
        plan = _plan(symbol, last.close + a / 4, 2 * a, self.reward_risk, self.name,
                     f"close {last.close} above {self.lookback}-day high {prior_high}, "
                     f"volume {vol_ratio:.1f}x average, uptrend")
        return Signal(plan, vol_ratio) if plan else None


def market_uptrend(market: BarView | None) -> bool:
    """SPY closed above its 200-day average on the signal day. No data = no."""
    if market is None or len(market) == 0:
        return False
    trend = sma(market, 200)
    return trend is not None and market[-1].close > trend


class TrendPullbackV2(TrendPullback):
    """v2 (2026-12-04), changes decided before running, after v1 failed:

    1. Market filter: no new entries unless SPY is above its 200-day average
       (v1 lost most in the 2021-22 decline).
    2. Exit on strength: sell at the next open after the first close above the
       5-day average (v1 rarely reached 2R; 302 of 682 trades timed out). The
       2R target and the stop stay in place as the broker bracket.
    """

    name = "trend_pullback_v2"
    needs_market = True
    market: BarView | None = None

    def scan(self, symbol: str, bars: BarView) -> Signal | None:
        if not market_uptrend(self.market):
            return None
        return super().scan(symbol, bars)

    def exit_signal(self, symbol: str, bars: BarView, entry_day) -> bool:
        fast = sma(bars, 5)
        return fast is not None and bars[-1].close > fast


class BreakoutV2(Breakout):
    """v2 (2026-12-04): v1 plus the SPY 200-day market filter. Nothing else changed."""

    name = "breakout_v2"
    needs_market = True
    market: BarView | None = None

    def scan(self, symbol: str, bars: BarView) -> Signal | None:
        if not market_uptrend(self.market):
            return None
        return super().scan(symbol, bars)


register(StrategySpec(
    name=TrendPullback.name,
    description="Oversold 2-day dip in a stock above its 200-day average; 2R target",
    make=TrendPullback,
    grid=[{"rsi_max": r, "stop_atr": s} for r in (5, 10) for s in (1.5, 2.5)],
    default={"rsi_max": 10, "stop_atr": 1.5},
    max_hold_days=10,
))
register(StrategySpec(
    name=Breakout.name,
    description="New 20/55-day closing high on 1.5x volume in an uptrend; 2R or 3R target",
    make=Breakout,
    grid=[{"lookback": n, "reward_risk": r} for n in (20, 55) for r in (2, 3)],
    default={"lookback": 20, "reward_risk": 2},
    max_hold_days=30,
))
register(StrategySpec(
    name=TrendPullbackV2.name,
    description="v2: trend_pullback + SPY above its 200-day + sell on first close above the 5-day average",
    make=TrendPullbackV2,
    grid=[{"rsi_max": r, "stop_atr": s} for r in (5, 10) for s in (1.5, 2.5)],
    default={"rsi_max": 10, "stop_atr": 1.5},
    max_hold_days=10,
))
register(StrategySpec(
    name=BreakoutV2.name,
    description="v2: breakout + SPY above its 200-day average",
    make=BreakoutV2,
    grid=[{"lookback": n, "reward_risk": r} for n in (20, 55) for r in (2, 3)],
    default={"lookback": 20, "reward_risk": 2},
    max_hold_days=30,
))
