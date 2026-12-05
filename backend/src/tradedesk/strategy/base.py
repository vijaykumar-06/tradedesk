"""Strategy interface. A strategy reads bars and proposes TradePlans; nothing else.

Strategies never place orders (AGENTS.md rule 2). The same object is used by
the backtester and, in Phase 3, by the evening scanner, so a rule set is
tested exactly as it will run.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol, overload

from tradedesk.domain.models import Bar, TradePlan


@dataclass(frozen=True)
class Signal:
    plan: TradePlan
    score: float = 0.0  # higher = preferred when several signals compete for slots


class Strategy(Protocol):
    name: str
    warmup: int  # bars of history needed before the first signal

    def scan(self, symbol: str, bars: BarView) -> Signal | None:
        """Called after the close of `bars[-1]`. A plan is entered at the next session."""
        ...


# Optional extras a strategy may define (the engine checks with getattr):
#
#   needs_market = True
#       The engine sets `strategy.market` to a BarView of the market index
#       (SPY) ending on the same day as `bars`, before every scan / exit call.
#
#   def exit_signal(self, symbol: str, bars: BarView, entry_day: date) -> bool
#       Called after each close for open positions. True = sell at the next
#       session's open (live: the evening scanner raises a "sell at open" alert).
#
#   def trail_stop(self, symbol: str, bars: BarView, entry_day: date,
#                  current_stop: Decimal) -> Decimal | None
#       Called after each close for open positions. A higher value raises the
#       stop for the next session; lower values are ignored (live: the scanner
#       proposes moving the broker stop up, through ExecutionService).


class BarView(Sequence[Bar]):
    """Read-only view of bars[0:end] so a strategy cannot see the future.

    Indexing past the end raises IndexError, and negative indexes count back
    from the end of the view, not of the full history.
    """

    __slots__ = ("_bars", "_end")

    def __init__(self, bars: Sequence[Bar], end: int | None = None) -> None:
        self._bars = bars
        self._end = len(bars) if end is None else max(0, min(end, len(bars)))

    def __len__(self) -> int:
        return self._end

    @overload
    def __getitem__(self, i: int) -> Bar: ...
    @overload
    def __getitem__(self, i: slice) -> list[Bar]: ...

    def __getitem__(self, i: int | slice) -> Bar | list[Bar]:
        if isinstance(i, slice):
            return [self._bars[j] for j in range(*i.indices(self._end))]
        if i < 0:
            i += self._end
        if not 0 <= i < self._end:
            raise IndexError("bar index outside the visible history")
        return self._bars[i]

    def __iter__(self) -> Iterator[Bar]:
        for j in range(self._end):
            yield self._bars[j]

    def closes(self, n: int) -> list[Decimal]:
        """The last n closes, oldest first."""
        return [self._bars[j].close for j in range(max(0, self._end - n), self._end)]
