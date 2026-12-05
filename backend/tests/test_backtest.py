"""Backtester: fills, exits, costs, risk rules, no look-ahead, metrics, walk-forward."""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest

from tradedesk.backtest.engine import BacktestConfig, Backtester, ibkr_fee
from tradedesk.backtest.metrics import buy_and_hold, compute_metrics, equity_metrics
from tradedesk.backtest.passmarks import PassMarks, judge, passed
from tradedesk.backtest.walkforward import make_folds, walk_forward
from tradedesk.data.calendar import UsEquityCalendar, session_date
from tradedesk.domain.models import Bar, TradePlan
from tradedesk.strategy.base import BarView, Signal
from tradedesk.strategy.indicators import atr, ema, highest_high, rsi, sma

CAL = UsEquityCalendar()
DAYS = CAL.trading_days(date(2024, 1, 2), date(2024, 3, 28))
D = Decimal


def bar(sym: str, day: date, o, h, low, c, vol=1_000_000) -> Bar:
    return Bar(symbol=sym, ts=CAL.session_close(day), open=D(str(o)), high=D(str(h)),
               low=D(str(low)), close=D(str(c)), volume=vol, source="ibkr")


def flat(sym: str, days=DAYS, price=100) -> list[Bar]:
    return [bar(sym, d, price, price + 0.5, price - 0.5, price) for d in days]


def with_bars(base: list[Bar], replacements: dict[int, tuple]) -> list[Bar]:
    out = list(base)
    for i, ohlc in replacements.items():
        out[i] = bar(base[i].symbol, session_date(base[i].ts), *ohlc)
    return out


class Scripted:
    """Signals given plans on given days and checks it never sees the future."""

    name = "scripted"
    warmup = 1

    def __init__(self, plans: dict[tuple[str, date], tuple[TradePlan, float]]) -> None:
        self.plans = plans
        self.seen: list[tuple[date, int]] = []

    def scan(self, symbol: str, bars: BarView) -> Signal | None:
        day = session_date(bars[-1].ts)
        self.seen.append((day, len(bars)))
        with pytest.raises(IndexError):
            bars[len(bars)]  # the next bar is not visible
        hit = self.plans.get((symbol, day))
        return Signal(hit[0], hit[1]) if hit else None


def plan(sym="AAA", entry=100, stop=98, target=104) -> TradePlan:
    return TradePlan(symbol=sym, entry=D(str(entry)), stop=D(str(stop)), target=D(str(target)))


def run(bars: dict, plans: dict, limits, **cfg):
    config = BacktestConfig(start=DAYS[0], end=DAYS[-1], limits=limits, **cfg)
    strategy = Scripted({k: (v, 1.0) if isinstance(v, TradePlan) else v for k, v in plans.items()})
    return Backtester(strategy, bars, config).run(), strategy


# ---- costs and views ------------------------------------------------------------
def test_ibkr_fee():
    assert ibkr_fee(20, D("100")) == D("1")          # minimum
    assert ibkr_fee(1000, D("50")) == D("5")         # per share
    assert ibkr_fee(10, D("5")) == D("0.5")          # capped at 1% of value


def test_barview_hides_the_future():
    bars = flat("AAA")
    view = BarView(bars, 5)
    assert len(view) == 5 and view[-1] is bars[4] and view[0] is bars[0]
    assert len(view[:]) == 5 and list(view) == bars[:5]
    with pytest.raises(IndexError):
        view[5]
    assert view.closes(10) == [D(100)] * 5


def test_indicators():
    bars = [bar("X", d, i, i + 1, i - 1, i) for i, d in enumerate(DAYS[:30], start=1)]
    view = BarView(bars)
    assert sma(view, 3) == D(29)  # 28, 29, 30
    assert sma(BarView(bars, 2), 3) is None
    assert ema(view, 5) is not None and ema(view, 5) < D(30)
    assert atr(view, 14) == D(2)  # high-low = 2 each day, gaps of 1
    assert rsi(view, 14) == D(100)  # only gains
    assert highest_high(view, 5, skip_last=1) == D(30)  # bars 25..29 -> high 30


# ---- fills and exits --------------------------------------------------------------
def test_entry_at_limit_then_target(limits):
    bars = with_bars(flat("AAA"), {1: (101, 101.5, 99.5, 100.5), 2: (101, 104.5, 100.8, 104)})
    res, strat = run({"AAA": bars}, {("AAA", DAYS[0]): plan()}, limits)
    (t,) = res.trades
    assert (t.entry_day, t.entry_price, t.quantity) == (DAYS[1], D("100.0000"), 20)
    assert (t.exit_day, t.exit_price, t.exit_reason) == (DAYS[2], D("104.0000"), "target")
    assert t.pnl == D("78.0000") and t.r_multiple == D("1.950") and t.hold_days == 1
    assert res.equity[-1][1] == D("10078.0000")
    assert all(n == DAYS.index(d) + 1 for d, n in strat.seen)  # one more bar each day, no more


def test_gap_below_limit_fills_at_open(limits):
    bars = with_bars(flat("AAA"), {1: (99.5, 100.2, 99.0, 100)})
    res, _ = run({"AAA": bars}, {("AAA", DAYS[0]): plan()}, limits)
    assert res.trades[0].entry_price == D("99.5000")


def test_unfilled_entry_expires(limits):
    bars = with_bars(flat("AAA", price=105), {})
    res, _ = run({"AAA": bars}, {("AAA", DAYS[0]): plan()}, limits)
    assert res.trades == [] and res.unfilled == 1


def test_stop_gap_fills_at_open_less_slippage(limits):
    bars = with_bars(flat("AAA"), {1: (100, 100.4, 99.9, 100.2), 2: (97, 97.5, 96, 96.5)})
    res, _ = run({"AAA": bars}, {("AAA", DAYS[0]): plan()}, limits)
    t = res.trades[0]
    assert (t.exit_reason, t.exit_price) == ("stop", D("96.9515"))  # 97 less 5 bps
    assert t.r_multiple < D("-1")  # gap and costs make it worse than -1R


def test_entry_day_counts_stop_but_not_target(limits):
    stopped = with_bars(flat("AAA"), {1: (101, 105, 97.5, 99)})
    res, _ = run({"AAA": stopped}, {("AAA", DAYS[0]): plan()}, limits)
    assert res.trades[0].exit_reason == "stop" and res.trades[0].exit_day == DAYS[1]

    no_target = with_bars(flat("AAA"), {1: (101, 105, 99.8, 101), 2: (101, 101.5, 100.5, 101)})
    res, _ = run({"AAA": no_target}, {("AAA", DAYS[0]): plan()}, limits)
    assert res.trades[0].exit_day != DAYS[1]  # high of 105 on the entry day is ignored


def test_time_exit_and_end_of_test(limits):
    bars = with_bars(flat("AAA"), {1: (100, 100.4, 99.9, 100.2)})
    res, _ = run({"AAA": bars}, {("AAA", DAYS[0]): plan()}, limits, max_hold_days=3)
    t = res.trades[0]
    assert t.exit_reason == "time" and t.exit_day == DAYS[3] and t.hold_days == 2

    res, _ = run({"AAA": bars}, {("AAA", DAYS[0]): plan()}, limits, max_hold_days=500)
    assert res.trades[0].exit_reason == "end" and res.trades[0].exit_day == DAYS[-1]
    assert res.equity[-1][1] == D(10000) + res.trades[0].pnl


# ---- live risk rules ---------------------------------------------------------------
def test_risk_engine_limits_apply(limits):
    syms = ["AAA", "BBB", "CCC", "DDD"]
    bars = {s: with_bars(flat(s), {1: (100, 100.4, 99.9, 100.2)}) for s in syms}
    plans = {(s, DAYS[0]): (plan(s), score) for s, score in zip(syms, [1, 4, 3, 2], strict=True)}
    plans[("AAA", DAYS[1])] = (plan("AAA"), 9.0)               # duplicate of a pending/open symbol
    plans[("EEE", DAYS[0])] = (plan("EEE", target=101), 9.0)   # reward/risk 0.5
    bars["EEE"] = flat("EEE")
    res, _ = run(bars, plans, limits)
    assert {t.symbol for t in res.trades} == {"BBB", "CCC", "DDD"}  # best three scores
    assert res.blocked["reward_risk"] == 1
    assert res.blocked["max_open_positions"] >= 1


def test_daily_loss_blocks_new_entries(limits):
    limits = limits.model_copy(update={"max_daily_loss": D("30")})
    bars = {"AAA": with_bars(flat("AAA"), {1: (100, 100.4, 99.9, 100.2), 2: (97, 97.5, 96, 96.5)}),
            "BBB": flat("BBB")}
    plans = {("AAA", DAYS[0]): plan("AAA"), ("BBB", DAYS[2]): plan("BBB")}
    res, _ = run(bars, plans, limits)
    assert [t.symbol for t in res.trades] == ["AAA"] and res.blocked["daily_loss"] == 1


# ---- metrics and pass marks ----------------------------------------------------------
def test_equity_metrics():
    eq = [(DAYS[i], D(v)) for i, v in enumerate([100, 110, 99, 121])]
    m = equity_metrics(eq)
    assert m["total_return"] == pytest.approx(0.21)
    assert m["max_drawdown"] == pytest.approx(0.1)
    assert m["yearly_returns"] == {2024: 0.21}


def test_trade_metrics_and_benchmark(limits):
    bars = with_bars(flat("AAA"), {1: (101, 101.5, 99.5, 100.5), 2: (101, 104.5, 100.8, 104)})
    res, _ = run({"AAA": bars}, {("AAA", DAYS[0]): plan()}, limits)
    m = compute_metrics(res.trades, res.equity)
    assert (m.trades, m.win_rate, m.expectancy_r, m.exits) == (1, 1.0, 1.95, {"target": 1})
    assert m.profit_factor == float("inf") and m.commissions == 2.0
    assert 0 < m.exposure < 0.1
    bench = buy_and_hold(bars, DAYS[0], DAYS[-1])
    assert bench.total_return == pytest.approx(0.0)


def test_judge():
    m = compute_metrics([], [(DAYS[0], D(100)), (DAYS[1], D(101))])
    marks = judge(m)
    assert not passed(marks) and {k.name for k in marks if not k.passed} >= {"trades", "expectancy"}
    lenient = PassMarks(min_trades=0, min_expectancy_r=-1, min_expectancy_r_ex_top5=-1,
                        min_profit_factor=0, max_drawdown=1, min_sharpe=-99,
                        min_positive_year_share=0)
    assert passed(judge(m, lenient))


# ---- walk-forward ------------------------------------------------------------------
def test_make_folds():
    folds = make_folds(date(2016, 1, 1), date(2026, 12, 4), 3, 1)
    assert folds[0] == (date(2016, 1, 1), date(2018, 12, 31), date(2019, 1, 1), date(2019, 12, 31))
    assert folds[-1][2:] == (date(2026, 1, 1), date(2026, 12, 4))
    assert len(folds) == 8


class EveryN:
    """Enters every n-th session at the close; the target is a parameter."""

    warmup = 1

    def __init__(self, params: dict) -> None:
        self.params, self.name = params, "every_n"

    def scan(self, symbol: str, bars: BarView) -> Signal | None:
        if len(bars) % 5:
            return None
        c = bars[-1].close
        return Signal(TradePlan(symbol=symbol, entry=c, stop=(c * D("0.99")).quantize(D("0.01")),
                                target=(c * (1 + D(str(self.params["t"])))).quantize(D("0.01"))))


def test_walk_forward_uses_only_test_windows(limits):
    days = CAL.trading_days(date(2020, 1, 2), date(2024, 12, 31))
    bars, price = [], D(50)
    for d in days:  # steady 0.2% a day uptrend with a 1% range
        o = price * D("1.001")
        price = price * D("1.002")
        bars.append(Bar(symbol="UP", ts=CAL.session_close(d), open=o.quantize(D("0.01")),
                        high=(price * D("1.005")).quantize(D("0.01")),
                        low=(o * D("0.995")).quantize(D("0.01")), close=price.quantize(D("0.01"))))
    base = BacktestConfig(start=date(2020, 1, 1), end=date(2024, 12, 31), limits=limits)
    grid = [{"t": 0.02}, {"t": 0.5}]
    wf = walk_forward(EveryN, grid, {"UP": bars}, base, train_years=2, test_years=1, min_trades=1)

    assert [f.test for f in wf.folds] == [(date(2022, 1, 1), date(2022, 12, 31)),
                                         (date(2023, 1, 1), date(2023, 12, 31)),
                                         (date(2024, 1, 1), date(2024, 12, 31))]
    assert all(t.entry_day >= date(2022, 1, 1) for t in wf.trades)
    # the chosen parameters really were the best on the training window
    first = wf.folds[0]
    scores = []
    for params in grid:
        res = Backtester(EveryN(params), {"UP": bars},
                         replace(base, start=first.train[0], end=first.train[1])).run()
        scores.append((compute_metrics(res.trades, res.equity).expectancy_r, params))
    assert first.params == max(scores, key=lambda s: s[0])[1]
    assert wf.metrics is not None and wf.metrics.trades == len(wf.trades) > 0
    assert wf.equity[0][0] >= date(2022, 1, 3)


def test_load_universe_tolerates_a_few_missing_days(tmp_path):
    from tradedesk.backtest.data import load_universe
    from tradedesk.data.store import BarStore

    store = BarStore(tmp_path)
    store.upsert("AVGO", "1d", "ibkr", [b for i, b in enumerate(flat("AVGO")) if i != 10])
    store.upsert("GAPS", "1d", "ibkr", [b for i, b in enumerate(flat("GAPS")) if i % 10 != 5])
    bad = flat("BAD")
    bad[3] = bar("BAD", DAYS[3], 100, 99, 98, 100)  # high below open
    store.upsert("BAD", "1d", "ibkr", bad)
    uni = load_universe(store, ["avgo", "gaps", "bad", "none"])
    assert set(uni.bars) == {"AVGO"} and "AVGO" in uni.tolerated
    assert set(uni.rejected) == {"GAPS", "BAD"} and uni.missing == ["NONE"]


# ---- strategy exits and market view -----------------------------------------------
class ExitAfterEntry(Scripted):
    """Signals once, then asks to exit at the first close after entry."""

    def exit_signal(self, symbol, bars, entry_day):
        return session_date(bars[-1].ts) >= entry_day


def test_exit_signal_sells_at_next_open(limits):
    bars = with_bars(flat("AAA"), {1: (100, 100.4, 99.9, 100.2), 2: (101, 101.5, 100.5, 101)})
    strat = ExitAfterEntry({("AAA", DAYS[0]): (plan(), 1.0)})
    res = Backtester(strat, {"AAA": bars},
                     BacktestConfig(start=DAYS[0], end=DAYS[-1], limits=limits)).run()
    (t,) = res.trades
    assert (t.exit_reason, t.exit_day, t.exit_price) == ("signal", DAYS[2], D("100.9495"))  # 101 - 5bps


class MarketWatcher(Scripted):
    needs_market = True
    market = None

    def scan(self, symbol, bars):
        assert self.market is not None
        if len(self.market):
            assert self.market[-1].ts == bars[-1].ts  # same day, never later
            with pytest.raises(IndexError):
                self.market[len(self.market)]
        return super().scan(symbol, bars)


def test_market_view_matches_the_day(limits):
    cfg = BacktestConfig(start=DAYS[0], end=DAYS[-1], limits=limits)
    spy = flat("SPY", price=400)
    Backtester(MarketWatcher({}), {"AAA": flat("AAA")}, cfg, market=spy).run()
    with pytest.raises(ValueError, match="market"):
        Backtester(MarketWatcher({}), {"AAA": flat("AAA")}, cfg)


class Trailing(Scripted):
    """Raises the stop to 1 below the latest close; tries to lower it once (ignored)."""

    def trail_stop(self, symbol, bars, entry_day, current_stop):
        close = bars[-1].close
        return close - 1 if close > 100 else current_stop - 5


def test_trailing_stop_only_moves_up(limits):
    bars = with_bars(flat("AAA"), {1: (100, 100.4, 99.9, 100.2), 2: (100.5, 102.5, 100.4, 102),
                                   3: (101.9, 102, 99.5, 100.5)})
    strat = Trailing({("AAA", DAYS[0]): (plan(target=110), 1.0)})
    res = Backtester(strat, {"AAA": bars}, BacktestConfig(start=DAYS[0], end=DAYS[-1], limits=limits)).run()
    (t,) = res.trades
    # after day 2 the stop is 101 (close 102 - 1); day 3 trades down through it
    assert (t.exit_reason, t.exit_day, t.exit_price) == ("trail", DAYS[3], D("100.9495"))
    assert t.stop == D("98")  # the trade keeps its initial stop for R calculations


def test_lite_bars_match_the_store(tmp_path):
    from tradedesk.backtest.data import read_lite
    from tradedesk.data.store import BarStore

    store = BarStore(tmp_path)
    store.upsert("AAA", "1d", "ibkr", flat("AAA"))
    store.upsert("BBB", "1d", "ibkr", flat("BBB"))
    full, lite, other = store.read("AAA", "1d", "ibkr"), read_lite(store, "aaa"), read_lite(store, "BBB")
    fields = ("symbol", "ts", "open", "high", "low", "close", "volume", "interval", "source")
    assert [[getattr(b, f) for f in fields] for b in full] == [[getattr(b, f) for f in fields] for b in lite]
    assert lite[0].close is other[0].close and lite[0].ts is other[0].ts  # shared objects
    assert read_lite(store, "NONE") == []
