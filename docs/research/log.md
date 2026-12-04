# Research log

One line per backtest run that is judged against `pass-marks.md`. Never delete
entries.

| Date | Strategy | Version | Change and reason | Result |
|---|---|---|---|---|
| 2026-12-04 | trend_pullback | v1 | First run (rules in `strategy/rules.py`, PR #8). 50 stocks, walk-forward 2020–2026 | **FAILED** – 682 trades, +0.034R, PF 1.07, max DD 14.7%, Sharpe 0.28, 4/7 years positive. Exits: 302 time, 286 stop, 75 target. SPY +124% |
| 2026-12-04 | breakout | v1 | First run (rules in `strategy/rules.py`, PR #8). Same data and test years | **FAILED** – 275 trades, +0.036R (−0.061R without top 5), PF 1.10, max DD 8.8%, Sharpe 0.26, 5/7 years positive |

Notes on v1 (2026-12-04):
- Commissions were $1,364 (pullback) and $550 (breakout) on a $10,000 account: IBKR's $1 minimum per fill costs about 0.04R per round trip at $50 risk. Both edges are close to zero before costs too, so costs are not the whole story.
- Pullback rarely reached its 2R target (75 of 682 trades); most exits were time exits. Its worst years were 2021–2022, when the market was falling or choppy.
- Breakout's small profit came from a few big winners (negative without the top 5).
