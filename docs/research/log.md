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
| 2026-12-04 | trend_pullback_v2 | v2 | SPY above its 200-day average + sell at the next open after the first close above the 5-day average (decided after v1, committed in 6594bcd before running) | **FAILED** – 971 trades, +0.004R, PF 1.02, max DD 6.6%, Sharpe 0.08, 3/7 years positive. Win rate 61% but wins are small; exits: 794 signal, 154 stop |
| 2026-12-04 | breakout_v2 | v2 | SPY above its 200-day average (same commit) | **FAILED** – 246 trades, +0.058R (−0.051R without top 5), PF 1.12, max DD 8.7%, Sharpe 0.27, 4/7 years positive |

Engine check (2026-12-04, not a judged run): a strategy that peeks 5 days ahead made +1.47R a trade (PF 18.8, +351%); random entries made −0.18R a trade and +0.5% in money (PF 1.00). The engine rewards a real edge and charges for none, so the v1/v2 results are genuine: both rule sets are close to random on these 50 large caps after costs.

Each rule set has one version left. Not to be used for small tweaks of the same idea.
| 2026-12-04 | earnings_drift | v1 | Gap up on heavy volume as an earnings proxy, trailing stop, 6-week hold (rules in e8f5ac9, committed before running). 50 large caps | **FAILED** – 105 trades, +0.041R (−0.167R without top 5), PF 1.34 ✅, max DD 7.2% ✅, Sharpe 0.39, 6/7 years positive ✅. Exits: 50 stop, 34 trail, 14 time, 4 target |

Notes on earnings_drift v1: the closest so far (three marks pass that the price-pattern rule sets failed), but only 105 trades on 50 large caps and the result leans on a few big winners. The drift is documented as stronger in smaller, less-followed companies. Planned v2, decided now and before seeing any other data: the same rules, unchanged, on the wider universe of mid and small caps that the insider data will supply.
