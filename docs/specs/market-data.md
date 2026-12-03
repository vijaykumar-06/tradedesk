# Spec: Market data (Phase 1)

**Owner directory:** `backend/src/tradedesk/data/`

## Interface

```python
class MarketDataSource(Protocol):
    def daily_bars(self, symbol: str, start: date, end: date) -> list[Bar]: ...
    def hourly_bars(self, symbol: str, start: date, end: date) -> list[Bar]: ...
    def next_earnings_date(self, symbol: str) -> date | None: ...
```

## Sources

1. **IBKR** (`reqHistoricalData`) — primary once Phase 1's adapter works. Respect
   IBKR pacing limits; cache everything.
2. **A free research source** for multi-year backtests when IBKR history is
   slow. Mark these bars `source="research"`; never use them to place orders.
3. **Earnings dates** from a free calendar source, cached daily.

## Storage

- Parquet files in `data/bars/{interval}/{symbol}.parquet`, append-only, with a
  `source` column.
- A `BarStore` class with `read(symbol, interval, start, end)` and
  `upsert(symbol, interval, bars)`.

## Requirements

- All timestamps in UTC; daily bars keyed by the US/Eastern session date.
- Adjusted prices (splits and dividends) for research; raw prices for order
  placement.
- Data-quality checks: no gaps on trading days, high ≥ max(open, close),
  low ≤ min(open, close), volume ≥ 0. Failures are logged and the symbol is
  skipped by the scanner that evening.

## Tests
Fixture CSVs in `backend/tests/fixtures/`; no network in unit tests.
