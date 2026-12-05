"""Rule sets on synthetic price series (no real market data in unit tests)."""

from __future__ import annotations

import math
from datetime import date
from decimal import Decimal

from tradedesk.data.calendar import UsEquityCalendar
from tradedesk.domain.models import Bar
from tradedesk.strategy import REGISTRY
from tradedesk.strategy.base import BarView
from tradedesk.strategy.indicators import atr
from tradedesk.strategy.rules import Breakout, BreakoutV2, TrendPullback, TrendPullbackV2

CAL = UsEquityCalendar()
DAYS = CAL.trading_days(date(2023, 1, 3), date(2024, 6, 28))
D = Decimal


def series(closes: list[float], volumes: list[int] | None = None) -> list[Bar]:
    bars, prev = [], closes[0]
    for i, (day, c) in enumerate(zip(DAYS, closes, strict=False)):
        o = prev
        bars.append(Bar(symbol="TST", ts=CAL.session_close(day), open=D(f"{o:.2f}"),
                        high=D(f"{max(o, c) * 1.004:.2f}"), low=D(f"{min(o, c) * 0.996:.2f}"),
                        close=D(f"{c:.2f}"), volume=(volumes or [1_000_000] * len(closes))[i]))
        prev = c
    return bars


def uptrend(n: int = 260) -> list[float]:
    return [50 + 0.08 * i + 0.6 * math.sin(i / 3) for i in range(n)]


def test_registry_and_grids():
    assert set(REGISTRY) == {"trend_pullback", "breakout", "trend_pullback_v2", "breakout_v2",
                             "insider_cluster", "earnings_drift", "fund_best_ideas", "superinvestors"}
    for spec in REGISTRY.values():
        assert spec.default in spec.grid and len(spec.grid) <= 4  # small grids: less curve fitting


def test_pullback_signals_on_sharp_dip_in_uptrend():
    closes = uptrend()
    closes[-2:] = [closes[-3] * 0.97, closes[-3] * 0.94]
    bars = BarView(series(closes))
    sig = TrendPullback({"rsi_max": 10, "stop_atr": 1.5}).scan("TST", bars)
    assert sig is not None
    p = sig.plan
    assert p.entry == bars[-1].close and p.strategy == "trend_pullback"
    assert p.stop <= p.entry - D("1.5") * atr(bars, 14)  # rounded down, never tighter
    assert p.reward_risk >= 2 and sig.score > 0
    assert "RSI(2)" in p.rationale


def test_pullback_needs_uptrend_and_a_dip():
    down = [80 - 0.08 * i + 0.6 * math.sin(i / 3) for i in range(260)]
    down[-2:] = [down[-3] * 0.97, down[-3] * 0.94]
    assert TrendPullback({"rsi_max": 10, "stop_atr": 1.5}).scan("TST", BarView(series(down))) is None
    closes = uptrend()
    closes[-1] = closes[-2] * 1.01  # up day: no dip
    assert TrendPullback({"rsi_max": 10, "stop_atr": 1.5}).scan("TST", BarView(series(closes))) is None
    short = BarView(series(uptrend(150)))
    assert TrendPullback({"rsi_max": 10, "stop_atr": 1.5}).scan("TST", short) is None  # no SMA200 yet


def test_breakout_needs_new_high_and_volume():
    closes = uptrend()
    closes[-1] = max(closes[-21:-1]) * 1.04
    vols = [1_000_000] * len(closes)
    vols[-1] = 2_000_000
    bars = BarView(series(closes, vols))
    sig = Breakout({"lookback": 20, "reward_risk": 3}).scan("TST", bars)
    assert sig is not None and sig.score >= 1.9
    p = sig.plan
    assert p.entry > bars[-1].close and p.reward_risk >= 3

    vols[-1] = 1_100_000  # not enough volume
    assert Breakout({"lookback": 20, "reward_risk": 3}).scan("TST", BarView(series(closes, vols))) is None
    closes[-1] = closes[-2]  # no new high
    vols[-1] = 2_000_000
    assert Breakout({"lookback": 20, "reward_risk": 3}).scan("TST", BarView(series(closes, vols))) is None


def test_plans_pass_the_reward_risk_check(limits):
    closes = uptrend()
    closes[-2:] = [closes[-3] * 0.97, closes[-3] * 0.94]
    for params in REGISTRY["trend_pullback"].grid:
        sig = TrendPullback(params).scan("TST", BarView(series(closes)))
        assert sig is not None and sig.plan.reward_risk >= limits.min_reward_risk


def dip_bars() -> BarView:
    closes = uptrend()
    closes[-2:] = [closes[-3] * 0.97, closes[-3] * 0.94]
    return BarView(series(closes))


def test_v2_market_filter():
    up_market = BarView(series(uptrend()))
    down_market = BarView(series([80 - 0.08 * i for i in range(260)]))
    params = {"rsi_max": 10, "stop_atr": 1.5}
    s = TrendPullbackV2(params)
    s.market = up_market
    assert s.scan("TST", dip_bars()) is not None
    s.market = down_market
    assert s.scan("TST", dip_bars()) is None
    s.market = BarView([], 0)  # no market data that day
    assert s.scan("TST", dip_bars()) is None

    closes = uptrend()
    closes[-1] = max(closes[-21:-1]) * 1.04
    vols = [1_000_000] * len(closes)
    vols[-1] = 2_000_000
    b = BreakoutV2({"lookback": 20, "reward_risk": 2})
    b.market = down_market
    assert b.scan("TST", BarView(series(closes, vols))) is None
    b.market = up_market
    assert b.scan("TST", BarView(series(closes, vols))) is not None


def test_v2_pullback_exits_on_close_above_5_day_average():
    s = TrendPullbackV2({"rsi_max": 10, "stop_atr": 1.5})
    assert not s.exit_signal("TST", dip_bars(), DAYS[0])  # still below the 5-day average
    closes = uptrend()
    closes[-3:] = [closes[-4] * 0.95, closes[-4] * 0.94, closes[-4] * 1.02]
    assert s.exit_signal("TST", BarView(series(closes)), DAYS[0])


# ---- earnings_drift ------------------------------------------------------------------
def gap_series(gap=0.06, held=0.07, vol_mult=3.0, high_mult=1.01) -> list[Bar]:
    """80 quiet sessions, then a gap day: open +gap, close +held, high = high_mult x max(open, close)."""
    bars = series([50 + 0.02 * i for i in range(80)])
    prev = bars[-2].close
    o, c = prev * D(str(1 + gap)), prev * D(str(1 + held))
    low, high = min(o, c) * D("0.99"), max(o, c) * D(str(high_mult))
    bars[-1] = Bar(symbol="TST", ts=bars[-1].ts, open=o.quantize(D("0.01")), high=high.quantize(D("0.01")),
                   low=low.quantize(D("0.01")), close=c.quantize(D("0.01")),
                   volume=int(1_000_000 * vol_mult))
    return bars


def test_drift_signals_on_held_gap_with_volume():
    from tradedesk.strategy.drift import EarningsDrift

    s = EarningsDrift({"gap_min": 0.03, "trail_atr": 3})
    sig = s.scan("TST", BarView(gap_series()))
    assert sig is not None
    p = sig.plan
    assert p.entry > gap_series()[-1].close and p.stop < gap_series()[-1].low
    assert p.reward_risk >= 4 and "gap +" in p.rationale


def test_drift_rejects_weak_or_suspicious_gaps():
    from tradedesk.strategy.drift import EarningsDrift

    s = EarningsDrift({"gap_min": 0.03, "trail_atr": 3})
    assert s.scan("TST", BarView(gap_series(vol_mult=1.5))) is None   # not enough volume
    assert s.scan("TST", BarView(gap_series(gap=0.25, held=0.26))) is None  # takeover-size jump
    assert s.scan("TST", BarView(gap_series(held=0.01))) is None      # gap faded
    assert s.scan("TST", BarView(gap_series(high_mult=1.25))) is None  # closed in the lower half
    assert EarningsDrift({"gap_min": 0.08, "trail_atr": 3}).scan("TST", BarView(gap_series())) is None


def test_drift_trailing_stop_follows_highest_close():
    from tradedesk.strategy.drift import EarningsDrift
    from tradedesk.strategy.indicators import atr as atr_

    s = EarningsDrift({"gap_min": 0.03, "trail_atr": 2})
    bars = BarView(series(uptrend(80)))
    entry_day = bars[-10].ts.date()
    expected = max(b.close for b in bars[-10:]) - 2 * atr_(bars, 14)
    assert s.trail_stop("TST", bars, entry_day, D(0)) == expected.quantize(D("0.01"), rounding="ROUND_FLOOR")
