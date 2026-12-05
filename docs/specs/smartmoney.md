# Spec: Smart-money signals (Phase 2)

**Owner directory:** `backend/src/tradedesk/smartmoney/`

## Insider purchases (`smartmoney/form4.py`)
- Source: the SEC's quarterly insider-transaction data sets (Forms 3/4/5),
  `https://www.sec.gov/files/structureddata/data/insider-transactions-data-sets/YYYYqN_form345.zip`
  (with a fallback path). About 10 MB a quarter, kept in `data/sec/form345/`.
- `SEC_USER_AGENT` must be set (the SEC asks for a name and email); downloads
  pause 0.5 s between files.
- Kept: Form 4 and 4/A, transaction code `P` (open-market purchase), acquired,
  shares and price > 0, by an officer or director. Ten-percent owners alone
  (often funds) are excluded. For joint filings the first owner is credited.
- Saved to `data/sec/purchases.parquet`.

## Cluster buys (`smartmoney/clusters.py`)
An event is when at least `min_insiders` different officers/directors have
bought within `window_days` (14) for at least `min_value` ($100,000). It is
dated by the **filing date** of the purchase that completes the cluster, and
only filings up to that date are used. A symbol then stays quiet for 90 days.

## Strategy `insider_cluster` (`strategy/insider.py`)
- Fires at the close of the first session **after** the filing date.
- Needs price ≥ $5, 50-day average dollar volume ≥ $2M, and the close within
  40% of the insiders' average price (guards against reused tickers and bad data).
- Entry: limit ¼ ATR above the close. Stop 2.5 × ATR(14). Target 2R or 3R.
  Time exit 40 sessions. Score: value in $M × number of insiders.
- Grid: min_insiders 2/3 × reward_risk 2/3. Universe: every symbol with a
  cluster (`data/sec/universe.txt`).

## Known biases
- **Survivorship:** symbols IBKR no longer knows (delisted, merged, renamed)
  have no price data, so their events can't be traded in the backtest. The
  backtest prints how many symbols are missing. Treat a pass with caution if
  many are.
- Filing *time* is not in the data set, so the signal waits for the next
  session's close. That's one day later than strictly necessary, which is
  conservative.

## Tools
1. `python scripts/insider_data.py` downloads, parses and writes the universe.
2. `python scripts/fetch_bars.py --file data/sec/universe.txt` fetches prices.
3. `python scripts/backtest.py insider_cluster` runs the walk-forward test.
