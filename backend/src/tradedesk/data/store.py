"""Parquet bar storage: `{data_dir}/bars/{source}/{interval}/{SYMBOL}.parquet`.

One file per source so raw broker bars and adjusted research bars can never be
mixed up. Writes go to a temporary file that then replaces the original, so a
crash mid-write leaves the previous file intact.
"""

from __future__ import annotations

import os
import re
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_EVEN, Decimal
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from tradedesk.domain.models import Bar

from .calendar import session_date
from .sources import INTERVALS, MarketDataError

PRICE = pa.decimal128(18, 6)
QUANTUM = Decimal("0.000001")
MAX_PRICE = Decimal("1e9")  # far above any real share price; split-adjusted junk can exceed 1e12
SCHEMA = pa.schema([
    ("ts", pa.timestamp("us", tz="UTC")),
    ("symbol", pa.string()),
    ("open", PRICE),
    ("high", PRICE),
    ("low", PRICE),
    ("close", PRICE),
    ("volume", pa.int64()),
    ("interval", pa.string()),
    ("source", pa.string()),
])
_SAFE_NAME = re.compile(r"^[A-Z0-9][A-Z0-9.\-]{0,19}$")
_SAFE_SOURCE = re.compile(r"^[a-z][a-z0-9_]{0,19}$")


def _price(v: Decimal) -> Decimal:
    return v.quantize(QUANTUM, rounding=ROUND_HALF_EVEN)


class BarStore:
    def __init__(self, data_dir: Path) -> None:
        self.root = Path(data_dir) / "bars"

    def path(self, symbol: str, interval: str, source: str) -> Path:
        symbol = symbol.upper()
        if not _SAFE_NAME.match(symbol):
            raise MarketDataError(f"Invalid symbol {symbol!r}")
        if interval not in INTERVALS:
            raise MarketDataError(f"Unsupported interval {interval!r}")
        if not _SAFE_SOURCE.match(source):
            raise MarketDataError(f"Invalid source {source!r}")
        return self.root / source / interval / f"{symbol}.parquet"

    def read(self, symbol: str, interval: str, source: str,
             start: date | None = None, end: date | None = None) -> list[Bar]:
        """Stored bars with session date in [start, end] (inclusive), oldest first."""
        path = self.path(symbol, interval, source)
        if not path.exists():
            return []
        bars = [
            Bar(symbol=r["symbol"], ts=r["ts"], open=r["open"], high=r["high"], low=r["low"],
                close=r["close"], volume=r["volume"], interval=r["interval"], source=r["source"])
            for r in pq.read_table(path, schema=SCHEMA).to_pylist()
        ]
        if start or end:
            bars = [b for b in bars
                    if (start is None or session_date(b.ts) >= start)
                    and (end is None or session_date(b.ts) <= end)]
        return bars

    def last_ts(self, symbol: str, interval: str, source: str) -> datetime | None:
        bars = self.read(symbol, interval, source)
        return bars[-1].ts if bars else None

    def upsert(self, symbol: str, interval: str, source: str, bars: list[Bar]) -> int:
        """Add or replace bars by timestamp. Returns the number of rows added or changed."""
        symbol = symbol.upper()
        path = self.path(symbol, interval, source)
        for b in bars:
            if b.symbol.upper() != symbol or b.interval != interval or b.source != source:
                raise MarketDataError(f"Bar {b.symbol}/{b.interval}/{b.source} does not belong in "
                                      f"{symbol}/{interval}/{source}")
            if b.ts.tzinfo is None:
                raise MarketDataError("Bar timestamps must be timezone-aware")
            if max(b.open, b.high, b.low, b.close) >= MAX_PRICE:
                raise MarketDataError(
                    f"{symbol}: price {max(b.open, b.high, b.low, b.close):.0f} on {b.ts.date()} is not a "
                    "usable share price (usually many reverse splits); not stored")
        merged = {b.ts: b for b in self.read(symbol, interval, source)}
        changed = 0
        for b in bars:
            b = b.model_copy(update={
                "ts": b.ts.astimezone(UTC), "symbol": symbol,
                "open": _price(b.open), "high": _price(b.high),
                "low": _price(b.low), "close": _price(b.close),
            })
            if merged.get(b.ts) != b:
                merged[b.ts] = b
                changed += 1
        if changed:
            self._write(path, [merged[ts] for ts in sorted(merged)])
        return changed

    def symbols(self, interval: str, source: str) -> list[str]:
        folder = self.root / source / interval
        return sorted(p.stem for p in folder.glob("*.parquet")) if folder.exists() else []

    @staticmethod
    def _write(path: Path, bars: list[Bar]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        table = pa.Table.from_pylist([b.model_dump() for b in bars], schema=SCHEMA)
        tmp = path.with_suffix(".parquet.tmp")
        pq.write_table(table, tmp)
        os.replace(tmp, path)
