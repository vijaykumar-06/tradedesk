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
| 2026-12-05 | insider_cluster | v1 | First run (rules in PR #10, committed before running). Universe: every stock with a cluster buy; 1,996 had IBKR data (2,087 of 4,109 did not: delisted, merged or renamed) | **FAILED** – 182 trades, −0.045R (−0.139R without top 5), PF 0.90, max DD 8.0%, Sharpe −0.16, 3/7 years positive. Exits: 86 stop, 65 time, 17 target, 14 end |
| 2026-12-05 | earnings_drift | v2 | Same rules as v1, unchanged, on the insider universe (planned in the v1 entry). 1,995 symbols with data | **FAILED** – 423 trades, −0.087R (−0.164R without top 5), PF 0.91, max DD 14.0%, Sharpe −0.22, 3/7 years positive. Exits: 202 trail, 164 stop, 23 time, 17 target, 17 end |

Notes (2026-12-05):
- Survivorship: about a third of the insider-universe stocks have no IBKR history, so their events could not be tested. Missing stocks include both failures (delistings) and takeovers, so the direction of the bias is unclear; the results are clearly negative either way.
- insider_cluster: buying the session after the filing (as designed, to avoid look-ahead) is too late. This matches published work showing most of the cluster-buy gain comes before or on the filing day.
- earnings_drift on small and mid caps did worse than on large caps (−0.087R vs +0.041R): wider spreads and sharper reversals, and the stand-in for earnings day (a big gap on heavy volume) also catches other news.
- Status after 2026-12-05: six judged runs over four ideas, none close to the pass marks. Every extra idea tested on the same data raises the chance of a lucky false pass, so further ideas should be few and well founded.
