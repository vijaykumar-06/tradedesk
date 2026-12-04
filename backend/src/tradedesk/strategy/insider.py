"""insider_cluster: buy after several insiders buy their own company's shares.

Signal: at the close of the first session after the filing that completed an
insider cluster (see smartmoney/clusters.py), if the stock is tradable (price
at least $5, 50-day average dollar volume at least $2M) and the price is close
to what insiders paid (within 40%: guards against reused tickers and bad data).
Entry: limit a quarter ATR above that close. Stop 2.5 x ATR(14). Target
`reward_risk` R. Time exit 40 sessions. Bigger clusters score higher.
"""

from __future__ import annotations

from collections import defaultdict
from decimal import Decimal
from functools import cache
from pathlib import Path

from tradedesk.data.calendar import session_date
from tradedesk.smartmoney.clusters import ClusterEvent, detect_clusters
from tradedesk.smartmoney.form4 import InsiderPurchase, load_purchases

from . import StrategySpec, register
from .base import BarView, Signal
from .indicators import atr, average_volume
from .rules import _plan

MIN_PRICE = Decimal("5")
MIN_DOLLAR_VOLUME = 2_000_000
MAX_PRICE_GAP = Decimal("0.4")


def purchases_path() -> Path:
    from tradedesk.config import Settings

    return Settings().data_dir / "sec" / "purchases.parquet"


@cache
def _events(path: str, mtime: float, min_insiders: int) -> dict[str, list[ClusterEvent]]:
    by_symbol: dict[str, list[ClusterEvent]] = defaultdict(list)
    for e in detect_clusters(load_purchases(Path(path)), min_insiders=min_insiders):
        by_symbol[e.symbol].append(e)
    return dict(by_symbol)


def cluster_symbols(min_insiders: int = 2) -> list[str]:
    path = purchases_path()
    if not path.exists():
        return []
    return sorted(_events(str(path), path.stat().st_mtime, min_insiders))


class InsiderCluster:
    name = "insider_cluster"
    warmup = 60

    def __init__(self, params: dict, purchases: list[InsiderPurchase] | None = None) -> None:
        self.params = dict(params)
        self.reward_risk = Decimal(str(params["reward_risk"]))
        min_insiders = int(params["min_insiders"])
        if purchases is not None:
            grouped: dict[str, list[ClusterEvent]] = defaultdict(list)
            for e in detect_clusters(purchases, min_insiders=min_insiders):
                grouped[e.symbol].append(e)
            self.events = dict(grouped)
        else:
            path = purchases_path()
            self.events = _events(str(path), path.stat().st_mtime, min_insiders) if path.exists() else {}

    def scan(self, symbol: str, bars: BarView) -> Signal | None:
        events = self.events.get(symbol)
        if not events or len(bars) < 2:
            return None
        today, prev = session_date(bars[-1].ts), session_date(bars[-2].ts)
        event = next((e for e in events if prev <= e.known_on < today), None)
        if event is None:
            return None
        last, a, vol = bars[-1], atr(bars, 14), average_volume(bars, 50)
        if not a or not vol or last.close < MIN_PRICE or float(last.close) * vol < MIN_DOLLAR_VOLUME:
            return None
        if event.avg_price <= 0 or abs(last.close / event.avg_price - 1) > MAX_PRICE_GAP:
            return None
        plan = _plan(symbol, last.close + a / 4, Decimal("2.5") * a, self.reward_risk, self.name,
                     f"{event.insiders} insiders bought ${event.value:,.0f} (filed {event.known_on}, "
                     f"avg ${event.avg_price}){' incl. CEO/CFO' if event.has_ceo_or_cfo else ''}")
        return Signal(plan, float(event.value) / 1e6 * event.insiders) if plan else None


register(StrategySpec(
    name=InsiderCluster.name,
    description="Buy after 2-3+ officers/directors buy their own stock within 14 days (SEC Form 4)",
    make=InsiderCluster,
    grid=[{"min_insiders": n, "reward_risk": r} for n in (2, 3) for r in (2, 3)],
    default={"min_insiders": 2, "reward_risk": 2},
    max_hold_days=40,
    universe=cluster_symbols,
))
