"""Insider cluster buys: several officers/directors buying the same stock in a short window.

An event is dated by the FILING date of the purchase that completes the
cluster, because that is when the market could know. Only filings up to that
date are used, so detection has no look-ahead. After an event a symbol is
quiet for `cooldown_days` so one buying spree is one event.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from .form4 import InsiderPurchase


@dataclass(frozen=True)
class ClusterEvent:
    symbol: str
    known_on: date          # filing date of the purchase that completed the cluster
    insiders: int           # distinct officers/directors buying in the window
    value: Decimal          # total purchase value in the window, USD
    avg_price: Decimal      # value-weighted price insiders paid
    names: tuple[str, ...]
    has_ceo_or_cfo: bool


def detect_clusters(purchases: list[InsiderPurchase], *, min_insiders: int = 2,
                    window_days: int = 14, min_value: Decimal = Decimal("100000"),
                    cooldown_days: int = 90) -> list[ClusterEvent]:
    by_symbol: dict[str, list[InsiderPurchase]] = defaultdict(list)
    for p in purchases:
        by_symbol[p.symbol].append(p)

    events: list[ClusterEvent] = []
    for symbol, rows in by_symbol.items():
        rows.sort(key=lambda p: (p.filing_date, p.accession))
        quiet_until: date | None = None
        for i, p in enumerate(rows):
            today = p.filing_date
            if quiet_until and today <= quiet_until:
                continue
            # everything filed up to today whose trade is inside the window
            window = [q for q in rows[: i + 1]
                      if q.filing_date <= today and q.trans_date >= today - timedelta(days=window_days)]
            # include later rows filed the same day (same-day filings are known together)
            window += [q for q in rows[i + 1:] if q.filing_date == today
                       and q.trans_date >= today - timedelta(days=window_days)]
            owners = {q.owner_cik for q in window}
            value = sum((q.value for q in window), Decimal(0))
            if len(owners) < min_insiders or value < min_value:
                continue
            shares = sum((q.shares for q in window), Decimal(0))
            titles = " ".join(q.title.upper() for q in window)
            events.append(ClusterEvent(
                symbol=symbol, known_on=today, insiders=len(owners), value=value,
                avg_price=(value / shares).quantize(Decimal("0.0001")) if shares else Decimal(0),
                names=tuple(sorted({q.owner_name for q in window})),
                has_ceo_or_cfo=any(t in titles for t in ("CEO", "CHIEF EXECUTIVE", "CFO",
                                                         "CHIEF FINANCIAL")),
            ))
            quiet_until = today + timedelta(days=cooldown_days)
    events.sort(key=lambda e: (e.known_on, e.symbol))
    return events
