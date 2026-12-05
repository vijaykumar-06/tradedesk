"""Backtest a registered strategy on stored daily bars.

    python scripts/backtest.py --list
    python scripts/backtest.py STRATEGY                        # default universe, walk-forward
    python scripts/backtest.py STRATEGY --simple               # one run with default parameters
    python scripts/backtest.py STRATEGY --symbols AAPL MSFT --start 2019-01-01
    python scripts/backtest.py earnings_drift --file data/sec/universe.txt

Uses bars from data/bars/ibkr/1d (download them with fetch_bars.py first).
Walk-forward: parameters are chosen on 3 years and tested on the next year,
rolling forward; only the test years count and are judged against the pass
marks in docs/research/pass-marks.md.
"""

from __future__ import annotations

import argparse
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

from tradedesk.backtest.data import load_universe
from tradedesk.backtest.engine import BacktestConfig, Backtester
from tradedesk.backtest.metrics import Metrics, buy_and_hold, compute_metrics
from tradedesk.backtest.passmarks import judge, passed
from tradedesk.backtest.walkforward import walk_forward
from tradedesk.config import RiskLimits, Settings
from tradedesk.data.store import BarStore
from tradedesk.strategy import REGISTRY

UNIVERSE = ("AAPL MSFT NVDA AMZN GOOGL META AVGO TSLA JPM V MA UNH XOM LLY JNJ PG HD COST WMT BAC "
            "KO PEP MRK ABBV CVX ADBE CRM ORCL AMD NFLX INTC CSCO QCOM TXN IBM CAT DE HON GE LMT "
            "UNP UPS NKE MCD SBUX DIS T VZ PFE TMO").split()
BENCHMARK = "SPY"


def show(title: str, m: Metrics) -> None:
    print(f"\n{title}")
    print(f"  {m.start} .. {m.end}   equity {m.start_equity:,.0f} -> {m.end_equity:,.0f}")
    print(f"  return {m.total_return:+.1%}  CAGR {m.cagr:+.1%}  max drawdown {m.max_drawdown:.1%}  "
          f"Sharpe {m.sharpe:.2f}")
    if m.trades:
        print(f"  trades {m.trades}  win rate {m.win_rate:.0%}  expectancy {m.expectancy_r:+.3f}R  "
              f"(without top 5: {m.expectancy_r_ex_top5:+.3f}R)  profit factor {m.profit_factor:.2f}")
        print(f"  avg hold {m.avg_hold_days:.1f} sessions  exposure {m.exposure:.0%}  "
              f"commissions ${m.commissions:,.0f}  exits {m.exits}")
    if m.yearly_returns:
        print("  by year: " + "  ".join(f"{y} {r:+.1%}" for y, r in m.yearly_returns.items()))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    parser.add_argument("strategy", nargs="?")
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--symbols", nargs="+")
    parser.add_argument("--file", type=Path, help="text file with one symbol per line")
    parser.add_argument("--start", type=date.fromisoformat)
    parser.add_argument("--end", type=date.fromisoformat)
    parser.add_argument("--simple", action="store_true", help="single run, default parameters")
    parser.add_argument("--cash", type=Decimal, default=Decimal("10000"))
    args = parser.parse_args()

    if args.list or not args.strategy:
        print("Strategies:" if REGISTRY else "No strategies registered yet.")
        for spec in REGISTRY.values():
            print(f"  {spec.name:20} {spec.description}")
        return 0
    spec = REGISTRY.get(args.strategy)
    if spec is None:
        print(f"Unknown strategy {args.strategy!r}. Use --list.")
        return 1

    settings = Settings()
    store = BarStore(settings.data_dir)
    if args.file:
        args.symbols = (args.symbols or []) + [x.strip().upper() for x in args.file.read_text().split()]
    symbols = args.symbols or (spec.universe() if spec.universe else UNIVERSE)
    print(f"Loading bars for {len(symbols)} symbols...", flush=True)
    uni = load_universe(store, symbols)
    if uni.missing:
        more = len(uni.missing) - 20
        shown = ", ".join(uni.missing[:20]) + (f" and {more} more" if more > 0 else "")
        print(f"No stored bars for {len(uni.missing)} of {len(symbols)} symbols: {shown}")
    for sym, report in uni.rejected.items():
        print(f"Skipped {sym}: {report.summary(limit=3)}")
    for sym, report in uni.tolerated.items():
        print(f"Using {sym} despite {report.summary(limit=3)}")
    if not uni.bars:
        return 1
    first = min(b[0].ts.date() for b in uni.bars.values())
    last = max(b[-1].ts.date() for b in uni.bars.values())
    start = args.start or date(first.year + 1, 1, 1)  # leave a year of history for indicators
    end = args.end or last
    cfg = BacktestConfig(start=start, end=end, starting_cash=args.cash, limits=RiskLimits(),
                         max_hold_days=spec.max_hold_days)
    print(f"{spec.name}: {len(uni.bars)} symbols, {start} .. {end}, starting cash ${args.cash:,}, "
          f"time exit after {spec.max_hold_days} sessions")

    market = store.read(BENCHMARK, "1d", "ibkr")
    if args.simple:
        res = Backtester(spec.make(spec.default), uni.bars, cfg, market=market).run()
        m = compute_metrics(res.trades, res.equity)
        show(f"Single run, parameters {spec.default} (in-sample: not judged)", m)
        print(f"  signals {res.signals}, blocked by risk {dict(res.blocked)}, unfilled {res.unfilled}")
        return 0

    wf = walk_forward(spec.make, spec.grid, uni.bars, cfg, progress=lambda s: print("  " + s),
                      market=market)
    assert wf.metrics is not None
    show("Walk-forward, test years only", wf.metrics)
    if market and wf.metrics.start and wf.metrics.end:
        show(f"Benchmark: buy and hold {BENCHMARK}",
             buy_and_hold(market, wf.metrics.start, wf.metrics.end, args.cash))
    marks = judge(wf.metrics)
    print("\nPass marks (docs/research/pass-marks.md):")
    for mark in marks:
        print(f"  [{'PASS' if mark.passed else 'FAIL'}] {mark.name:24} {mark.detail}")
    if not spec.judged:
        print("\nRESULT: NOT JUDGED - this rule set is for information only (see its description)")
        return 0
    print("\nRESULT:", "PASSED" if passed(marks) else "FAILED")
    return 0 if passed(marks) else 2


if __name__ == "__main__":
    sys.exit(main())
