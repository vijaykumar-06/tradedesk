"""Fund managers' big new bets, from 13F holdings.

A "best idea" event is a stock that makes up at least `min_weight` of a
manager's reported portfolio AND is new, or up at least `min_increase` in
shares, versus that manager's previous quarter. It is dated by the filing date.
Only quarters directly following the previous report count (no gaps), so a
manager returning after a break isn't treated as buying everything at once.

Managers: by default concentrated ones (5 to 40 positions), chosen by the same
rule every quarter. `famous=True` uses the FAMOUS list instead, which has
hindsight bias and is for information only.
"""

from __future__ import annotations

import itertools
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta

from .form13f import Holding, is_famous

MAX_QUARTER_GAP = timedelta(days=100)


@dataclass(frozen=True)
class FundEvent:
    cusip: str
    issuer: str
    cik: str
    manager: str
    known_on: date
    weight: float
    change: float  # share increase vs last quarter; inf = new position
    implied_price: float  # value / shares at quarter end


def best_idea_events(
    holdings: list[Holding],
    *,
    min_weight: float = 0.05,
    min_increase: float = 0.2,
    famous: bool = False,
    min_positions: int = 5,
    max_positions: int = 40,
) -> list[FundEvent]:
    filings: dict[str, dict[str, list[Holding]]] = defaultdict(lambda: defaultdict(list))
    for h in holdings:
        filings[h.cik][h.accession].append(h)

    events: list[FundEvent] = []
    for by_acc in filings.values():
        # one report per quarter: the earliest filed
        by_period: dict[date, list[Holding]] = {}
        for rows in sorted(by_acc.values(), key=lambda r: (r[0].period, r[0].filing_date)):
            by_period.setdefault(rows[0].period, rows)
        periods = sorted(by_period)
        for prev_period, period in itertools.pairwise(periods):
            rows = by_period[period]
            first = rows[0]
            if period - prev_period > MAX_QUARTER_GAP:
                continue
            if famous:
                if not is_famous(first.manager):
                    continue
            elif not (min_positions <= first.positions <= max_positions):
                continue
            before = {h.cusip: h.shares for h in by_period[prev_period]}
            for h in rows:
                if h.weight < min_weight:
                    continue
                old = before.get(h.cusip, 0)
                change = float("inf") if old == 0 else h.shares / old - 1
                if change < min_increase:
                    continue
                events.append(
                    FundEvent(
                        h.cusip,
                        h.issuer,
                        h.cik,
                        h.manager,
                        h.filing_date,
                        h.weight,
                        change,
                        h.value / h.shares if h.shares else 0.0,
                    )
                )
    events.sort(key=lambda e: (e.known_on, e.cusip, e.cik))
    return events


@dataclass(frozen=True)
class ConsensusEvent:
    cusip: str
    known_on: date
    managers: tuple[str, ...]
    implied_price: float
    avg_weight: float


def consensus(
    events: list[FundEvent], min_managers: int = 1, window_days: int = 60, cooldown_days: int = 90
) -> list[ConsensusEvent]:
    """Dates on which at least `min_managers` different managers' best ideas in the
    same stock have been filed within `window_days`. Uses only filings known by then."""
    by_cusip: dict[str, list[FundEvent]] = defaultdict(list)
    for e in events:
        by_cusip[e.cusip].append(e)
    out = []
    for cusip, rows in by_cusip.items():
        rows.sort(key=lambda e: e.known_on)
        quiet_until: date | None = None
        for _i, e in enumerate(rows):
            if quiet_until and e.known_on <= quiet_until:
                continue
            window = [r for r in rows if e.known_on - timedelta(days=window_days) <= r.known_on <= e.known_on]
            ciks = {r.cik for r in window}
            if len(ciks) < min_managers:
                continue
            out.append(
                ConsensusEvent(
                    cusip,
                    e.known_on,
                    tuple(sorted({r.manager for r in window})),
                    e.implied_price,
                    sum(r.weight for r in window) / len(window),
                )
            )
            quiet_until = e.known_on + timedelta(days=cooldown_days)
    out.sort(key=lambda c: (c.known_on, c.cusip))
    return out
