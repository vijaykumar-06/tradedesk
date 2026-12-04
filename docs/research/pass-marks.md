# Strategy pass marks

**Status: PROPOSED – the owner confirms or changes these before any strategy is
backtested.** After that they are frozen for Phase 2. The numbers live in code
in `backend/src/tradedesk/backtest/passmarks.py`; change both together, in a
separate commit, and never after seeing results for the strategy being judged.

## Why write them down first
With enough tries, any rule set can be made to look good on past data. Fixing
the bar in advance, testing only on years the parameters were not chosen on,
and limiting retries is what makes a "pass" mean something.

## How a strategy is tested
- **Data:** IBKR daily bars (split-adjusted, regular hours), 50 large US stocks
  across sectors (the `UNIVERSE` list in `scripts/backtest.py`). Benchmark: SPY.
- **Walk-forward:** parameters are chosen on 3 years and tested on the next
  year, rolling forward one year at a time. Testing starts in 2017 (2016 is
  indicator history), so the test years are 2020–2026: 7 years, including the
  2020 crash, the 2022 bear market and the recoveries. Only test years are judged.
- **Same rules as live:** the live `RiskEngine` sizes and checks every trade
  with the default limits (see `docs/SAFETY.md`): $10,000 starting equity, $50
  max loss per trade, 20% max position, 3 open positions, 3 trades a day,
  $150 daily loss limit, reward/risk ≥ 1.5.
- **Fills and costs:** limit entries valid for one session; stop exits at the
  stop or the gap open; on the entry day only the stop can trigger; IBKR fixed
  commissions both ways; 5 bps slippage on stop, time and final exits.
- **Not modelled:** historical earnings blackout (no free source for past
  earnings dates), dividends, borrow (long-only).

## The marks (all must pass)

| Mark | Threshold | In plain words |
|---|---|---|
| Trades | ≥ 100 | Enough trades that the result is not luck |
| Expectancy | ≥ +0.15R | The average trade earns at least 15% of what it risked, after costs |
| Expectancy without the 5 best trades | ≥ +0.05R | Not carried by a few lucky trades |
| Profit factor | ≥ 1.3 | Gross profit at least 1.3× gross loss |
| Max drawdown | ≤ 15% | Worst peak-to-trough fall of the account |
| Sharpe ratio | ≥ 0.7 | Returns are steady enough relative to their swings |
| Positive years | ≥ 60% of test years | Works in most years, not just one market |

Beating SPY's total return is **not** a mark: with 3 positions and $50 risk the
account is in cash much of the time. SPY is shown for context.

## Retry budget
Each rule set gets **at most 3 versions**. Every run is logged in
`docs/research/log.md` (date, strategy, version, what changed and why, result).
A strategy that fails three times is dropped, not tuned further.

## What a pass means
A pass only earns the strategy a place in Phase 4 paper trading. It does not
mean it will make money.
