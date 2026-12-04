# Spec: Market data (Phase 1)

**Owner directory:** `backend/src/tradedesk/data/`

## Interface

```python
class BarSource(Protocol):          # data/sources.py
    name: str                       # "ibkr" or "research"
    def bars(self, symbol: str, interval: str, start: date, end: date) -> list[Bar]: ...
```

`interval` is `"1d"` or `"1h"`. `start` and `end` are New York session dates,
both inclusive. `MarketDataService` (data/service.py) is what the rest of the
app uses: `update()` fetches what is missing, checks it and saves it; `bars()`
and `check()` read the store.

## Sources

| Source | Class | Prices | Use |
|---|---|---|---|
| `ibkr` | `IbkrHistory` (data/ibkr_history.py) | Raw `TRADES`, regular hours | Scanner, plans, orders |
| `research` | `TiingoSource` (data/tiingo.py) | Split- and dividend-adjusted, daily only | Backtests only, never orders |

- **IBKR** shares the broker's `ib_async` session. Requests go through a
  `RateLimiter` (55 per 10 minutes, 1 s apart) to stay inside IBKR's pacing
  rules. Hourly history is requested in 30-day chunks; daily in one request.
- **Tiingo** needs a free token (`TIINGO_API_KEY`). One request returns a
  symbol's whole history. The free plan allows about 50 requests an hour, so
  the limiter allows 45 and refuses rather than sleeping for an hour. The token
  is sent in the `Authorization` header, never in the URL.
  Stooq was considered and dropped: since 2026 it needs a captcha-issued key.
- **Earnings dates** (`data/earnings.py`): Finnhub's earnings calendar (free
  key, `FINNHUB_API_KEY`, sent in the `X-Finnhub-Token` header). One request per
  symbol per New York day, looking 30 days ahead, cached in
  `data/earnings/finnhub.json`. See "Earnings blackout" below.

## Timestamps

- All timestamps are UTC. `Bar.ts` is when the bar **closed**, so a backtest
  can never use a bar before it was complete.
- Daily bars: 16:00 New York on the session date (20:00 or 21:00 UTC).
- Hourly bars: the end of the hour (IBKR labels bars by their start; the first
  bar is 09:30–10:00), capped at 16:00 New York.
- `session_date(ts)` gives the New York date a bar belongs to.
- `UsEquityCalendar` (data/calendar.py) knows NYSE holidays by rule (Good
  Friday, observed weekend holidays, Juneteenth from 2022, no Friday closure for
  a Saturday New Year) plus one-off closures since 1994. Early closes are not
  modelled; they don't affect daily or hourly bars.

## Storage

- `data/bars/{source}/{interval}/{SYMBOL}.parquet` (one file per source, so raw
  and adjusted prices can never be mixed). Columns: ts, symbol, open, high, low,
  close (decimal128(18, 6)), volume, interval, source.
- `BarStore.read(symbol, interval, source, start, end)` and
  `BarStore.upsert(symbol, interval, source, bars)`. Upsert replaces bars with
  the same timestamp and returns how many rows were added or changed. Writes go
  to a temporary file that replaces the original.
- Symbols, intervals and source names are validated before they become paths.

## Update rules

- Never fetch past the last completed session (16:00 New York + 30 minutes)
  and never store a bar whose `ts` is in the future.
- IBKR: incremental. A run resumes 5 trading days before the last stored bar
  to pick up late corrections. First run: 10 years daily, 1 year hourly.
- Research: adjusted history changes after every split or dividend, so each
  update re-fetches from the first stored bar (still one request).

## Data quality

`check_bars()` (data/quality.py) reports: price ≤ 0, high < max(open, close),
low > min(open, close), negative volume, duplicates, bars on non-trading days,
non-UTC timestamps and, for daily bars, missing trading days. Failures are
logged and returned in `UpdateResult.report`; the scanner (Phase 2) skips
symbols whose last check failed.

## Earnings blackout

`ExecutionService` looks up the symbol when a plan is proposed **and again at
approval**, and passes the result to the risk engine in `RiskContext`.

- The nearest upcoming date from the plan (`TradePlan.next_earnings`, manual)
  or the calendar is used, so the calendar can only make the check stricter.
- A calendar date is copied into the plan's `next_earnings` for the record.
- "No earnings within 30 days" passes as `no earnings before <date>`.
- Unknown (no key, Finnhub down, cache older than 2 days) passes with
  `earnings date unknown - check manually`, as before. Any error in the lookup
  is caught; it can never break or loosen the risk check.

## Tools

- `python scripts/fetch_bars.py AAPL MSFT [--interval 1h] [--source research] [--start 2015-01-01]`
- `python scripts/fetch_bars.py --check AAPL` re-checks stored bars.
- `python scripts/earnings.py AAPL MSFT` shows the next earnings dates.
- API: `GET /bars/{symbol}`, `POST /bars/{symbol}/update`, `GET /earnings/{symbol}`.

## Tests

`backend/tests/test_market_data.py` with fixtures in `backend/tests/fixtures/`
(a CSV of November 2026 daily bars and a Tiingo JSON response). The IBKR
source is tested against `FakeIB`; no network in unit tests.
