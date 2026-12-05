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

## Fund managers' big bets (Form 13F)
- `smartmoney/form13f.py`: the SEC's 13F data sets (links read from the SEC's
  13F data-set page; 3-4 GB from 2016, kept in `data/sec/form13f/`). Original
  13F-HR reports only (amendments skipped); common-stock share positions (no
  options, no bonds) summed per CUSIP. VALUE is converted from thousands to
  dollars for filings before 2023-01-03. Stored: managers with at most 40
  positions, plus the famous list. Saved to `data/sec/fund_holdings.parquet`.
- `smartmoney/funds.py`: a **best idea** is a stock that's at least 5% or 10%
  of a manager's portfolio and is new, or up at least 20% in shares, versus the
  previous quarter (no gaps). It's dated by the filing date. Managers:
  concentrated (5-40 positions), picked by the same rule every quarter.
  `consensus` requires 1 or 2 different managers within 60 days, with a 90-day
  cooldown.
- `smartmoney/figi.py`: CUSIP to ticker via OpenFIGI (free; optional
  `OPENFIGI_API_KEY`), cached in `data/sec/cusip_tickers.json`.
- `strategy/funds.py`:
  - `fund_best_ideas` (judged) fires the session after the filing. Guards:
    price ≥ $5, ≥ $2M traded a day, close within 50% of the quarter-end price
    implied by the filing. Entry ¼ ATR above the close, stop 3 ATR, 4R cap,
    40-session time exit. Grid: min_weight 5%/10% × min_managers 1/2.
  - `superinvestors`: the same rule on famous managers (Berkshire, Scion,
    Pershing Square, Baupost and others). **Not judged**, because choosing
    managers we know did well is hindsight bias.

## Tools
1. `python scripts/insider_data.py` downloads, parses and writes the universe.
2. `python scripts/fetch_bars.py --file data/sec/universe.txt` fetches prices.
3. `python scripts/backtest.py insider_cluster` runs the walk-forward test.
4. `python scripts/fund_data.py`, then `python scripts/fetch_bars.py --file data/sec/fund_universe.txt`,
   then `python scripts/backtest.py fund_best_ideas` (and `superinvestors`).
