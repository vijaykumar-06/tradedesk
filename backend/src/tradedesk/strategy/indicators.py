"""Small, dependency-free indicators over a BarView. All use only visible bars."""

from __future__ import annotations

import itertools
from decimal import Decimal

from .base import BarView


def sma(bars: BarView, n: int) -> Decimal | None:
    closes = bars.closes(n)
    return sum(closes) / n if len(closes) == n else None


def ema(bars: BarView, n: int, lookback: int | None = None) -> Decimal | None:
    """EMA seeded with an SMA; `lookback` (default 4n) bounds the work per call."""
    closes = bars.closes(lookback or 4 * n)
    if len(closes) < n:
        return None
    k = Decimal(2) / (n + 1)
    value = sum(closes[:n]) / n
    for c in closes[n:]:
        value = c * k + value * (1 - k)
    return value


def atr(bars: BarView, n: int = 14) -> Decimal | None:
    """Average true range (simple average of the last n true ranges)."""
    if len(bars) < n + 1:
        return None
    window = bars[len(bars) - n - 1:]
    trs = [max(b.high - b.low, abs(b.high - prev.close), abs(b.low - prev.close))
           for prev, b in itertools.pairwise(window)]
    return sum(trs) / n


def rsi(bars: BarView, n: int = 14) -> Decimal | None:
    """Cutler's RSI (simple averages) over the last n changes."""
    closes = bars.closes(n + 1)
    if len(closes) < n + 1:
        return None
    gains = sum(max(b - a, Decimal(0)) for a, b in itertools.pairwise(closes))
    losses = sum(max(a - b, Decimal(0)) for a, b in itertools.pairwise(closes))
    if losses == 0:
        return Decimal(100)
    return Decimal(100) - Decimal(100) / (1 + gains / losses)


def highest_high(bars: BarView, n: int, skip_last: int = 0) -> Decimal | None:
    end = len(bars) - skip_last
    if end < n:
        return None
    return max(b.high for b in bars[end - n:end])


def lowest_low(bars: BarView, n: int, skip_last: int = 0) -> Decimal | None:
    end = len(bars) - skip_last
    if end < n:
        return None
    return min(b.low for b in bars[end - n:end])


def average_volume(bars: BarView, n: int) -> float | None:
    if len(bars) < n:
        return None
    return sum(b.volume for b in bars[len(bars) - n:]) / n
