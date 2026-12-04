# Spec: Backtest and strategies (Phase 2)

**Owner directories:** `backend/src/tradedesk/backtest/`, `backend/src/tradedesk/strategy/`

## Strategy interface (`strategy/base.py`)
```python
class Strategy(Protocol):
    name: str
    warmup: int                                     # bars needed before the first signal
    def scan(self, symbol: str, bars: BarView) -> Signal | None: ...
```
- `scan` runs after the close of `bars[-1]`; the plan's limit entry is valid
  for the next session. The same object will drive the evening scanner.
- `BarView` exposes only bars up to that day; indexing further raises.
- `Signal(plan, score)`: higher scores win when signals compete for slots.
- Strategies register a `StrategySpec(name, description, make, grid, default)`
  in `strategy.REGISTRY`. `grid` is the walk-forward parameter set (keep it
  small: every extra combination is another chance to fit noise).
- Indicators (`strategy/indicators.py`): SMA, EMA, ATR, RSI, highest high,
  lowest low, average volume, all over a `BarView`.

## Rule sets (`strategy/rules.py`)

| Name | Idea | Grid (walk-forward) | Time exit |
|---|---|---|---|
| `trend_pullback` | Close above SMA200 and RSI(2) ≤ `rsi_max`: buy the dip at the close; stop `stop_atr` × ATR(14); target 2R | rsi_max 5/10 × stop_atr 1.5/2.5 | 10 sessions |
| `breakout` | Close above the prior `lookback`-day high on ≥ 1.5× 50-day volume, SMA50 > SMA200: limit ¼ ATR above the close; stop 2 × ATR; target `reward_risk` R | lookback 20/55 × reward_risk 2/3 | 30 sessions |

Stops are rounded down and targets up to whole cents. Live trading has no
automatic time exit yet: the Phase 3 scanner must alert when a position
reaches its time limit, so live behaviour matches the backtest.

## Engine (`backtest/engine.py`)
Day by day over all symbols: fill pending entries → exits (stop first, then
target, then time) → expire entries → mark equity → scan → `RiskEngine.evaluate`
for each signal in score order. Rules and costs are in the module docstring and
`docs/research/pass-marks.md`.

## Metrics (`backtest/metrics.py`)
Return, CAGR, max drawdown, Sharpe (daily, annualised), trades, win rate,
expectancy in R (also without the top 5), profit factor, average hold,
exposure, commissions, exits by reason, return by calendar year;
buy-and-hold benchmark.

## Walk-forward (`backtest/walkforward.py`)
Train 3 years, test 1, roll yearly. Parameters with the best training
expectancy (at least 20 trades) are used for the test year. Test windows chain
their equity; open positions are closed at each window's end.

## Pass marks (`backtest/passmarks.py`)
See `docs/research/pass-marks.md`. `judge(metrics)` returns each mark with
PASS/FAIL.

## Tools
`python scripts/backtest.py --list`, `python scripts/backtest.py NAME`
(walk-forward, judged) or `--simple` (one in-sample run, not judged).

## Tests
`backend/tests/test_backtest.py`: fills, gaps, expiry, stop-first, entry-day
rule, time and end exits, risk limits (max positions, duplicates, reward/risk,
daily loss), no look-ahead, metrics, folds, parameter selection.
