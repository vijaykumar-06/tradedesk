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
from tradedesk.strategy.rules import Breakout, TrendPullback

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
    assert set(REGISTRY) == {"trend_pullback", "breakout"}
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
