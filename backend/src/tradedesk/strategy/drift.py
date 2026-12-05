"""earnings_drift: ride the weeks-long drift after a strong, high-volume gap up.

Stocks that gap up on big news (usually earnings) and hold the gap tend to
keep drifting up for weeks ("post-earnings announcement drift"). We have no
free history of earnings dates, so a gap on very heavy volume stands in for
the announcement.

Signal day (the gap day), all must hold:
- opened at least `gap_min` above the previous close, and closed at least
  `gap_min` above it too (the gap held);
- closed in the upper half of the day's range;
- opening gap at most 15% (bigger jumps are often takeovers, which then stall);
- volume at least 2.5x the 50 sessions before;
- price at least $5 and at least $2M traded a day on average.

Entry: limit a quarter ATR above the close, next session. Initial stop: a
quarter ATR below the gap day's low. Target 4R (a far cap; most exits are the
trailing stop or time). Trailing stop: highest close since entry minus
`trail_atr` x ATR(14), raised after each close, never lowered. Time exit 30
sessions (about six weeks). Score: volume ratio x gap size.
"""

from __future__ import annotations

from datetime import date
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal

from tradedesk.data.calendar import session_date
from tradedesk.domain.models import TradePlan

from . import StrategySpec, register
from .base import BarView, Signal
from .indicators import atr

CENT = Decimal("0.01")
MAX_GAP = Decimal("0.15")
MIN_VOLUME_RATIO = 2.5
MIN_PRICE = Decimal("5")
MIN_DOLLAR_VOLUME = 2_000_000
TARGET_R = Decimal("4")


class EarningsDrift:
    name = "earnings_drift"
    warmup = 60

    def __init__(self, params: dict) -> None:
        self.params = dict(params)
        self.gap_min = Decimal(str(params["gap_min"]))
        self.trail_atr = Decimal(str(params["trail_atr"]))

    def scan(self, symbol: str, bars: BarView) -> Signal | None:
        if len(bars) < 52:
            return None
        day, prev = bars[-1], bars[-2]
        if prev.close <= 0:
            return None
        # cheap price checks first: almost every day fails them
        gap = day.open / prev.close - 1
        held = day.close / prev.close - 1
        if not (self.gap_min <= gap <= MAX_GAP and held >= self.gap_min):
            return None
        if day.close < (day.high + day.low) / 2:
            return None
        before = bars[len(bars) - 51:len(bars) - 1]  # the 50 sessions before the gap day
        avg_vol = sum(b.volume for b in before) / len(before)
        a = atr(bars, 14)
        if not a or avg_vol <= 0:
            return None
        vol_ratio = day.volume / avg_vol
        if vol_ratio < MIN_VOLUME_RATIO:
            return None
        if day.close < MIN_PRICE or float(day.close) * avg_vol < MIN_DOLLAR_VOLUME:
            return None
        entry = (day.close + a / 4).quantize(CENT)
        stop = (day.low - a / 4).quantize(CENT, ROUND_FLOOR)
        if stop <= 0 or stop >= entry:
            return None
        target = (entry + (entry - stop) * TARGET_R).quantize(CENT, ROUND_CEILING)
        plan = TradePlan(symbol=symbol, entry=entry, stop=stop, target=target, strategy=self.name,
                         rationale=f"gap +{gap:.1%}, closed +{held:.1%} on {vol_ratio:.1f}x volume; "
                                   f"trailing stop {self.trail_atr} ATR")
        return Signal(plan, vol_ratio * float(gap) * 100)

    def trail_stop(self, symbol: str, bars: BarView, entry_day: date,
                   current_stop: Decimal) -> Decimal | None:
        a = atr(bars, 14)
        if not a:
            return None
        since = [b.close for b in bars[max(0, len(bars) - 60):] if session_date(b.ts) >= entry_day]
        if not since:
            return None
        return (max(since) - self.trail_atr * a).quantize(CENT, ROUND_FLOOR)


register(StrategySpec(
    name=EarningsDrift.name,
    description="Strong gap up on heavy volume (earnings proxy), held for up to 6 weeks with a trailing stop",
    make=EarningsDrift,
    grid=[{"gap_min": g, "trail_atr": t} for g in (0.03, 0.05) for t in (2, 3)],
    default={"gap_min": 0.03, "trail_atr": 3},
    max_hold_days=30,
))
