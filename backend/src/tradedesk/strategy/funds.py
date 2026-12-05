"""fund_best_ideas: follow fund managers' big new bets reported on Form 13F.

Signal: at the close of the first session after the filing that makes a stock
a "best idea" (see smartmoney/funds.py) for at least `min_managers` managers
within 60 days. Guards: price at least $5, $2M a day traded, and today's price
within 50% of the quarter-end price implied by the filing (catches wrong
CUSIP-to-ticker matches and reused tickers). Entry a quarter ATR above the
close; stop 3 x ATR(14); target 4R cap; time exit 40 sessions (13F filers hold
for months, but three open positions allow only so many long holds).

`superinvestors` is the same rule on the FAMOUS manager list (hindsight bias:
for information, not judged).
"""

from __future__ import annotations

import json
from collections import defaultdict
from decimal import Decimal
from functools import cache
from pathlib import Path

from tradedesk.data.calendar import session_date
from tradedesk.smartmoney.form13f import load_holdings
from tradedesk.smartmoney.funds import ConsensusEvent, best_idea_events, consensus

from . import StrategySpec, register
from .base import BarView, Signal
from .indicators import atr, average_volume
from .rules import _plan

MIN_PRICE = Decimal("5")
MIN_DOLLAR_VOLUME = 2_000_000
MAX_PRICE_GAP = 0.5


def data_dir() -> Path:
    from tradedesk.config import Settings

    return Settings().data_dir / "sec"


def _mtime(path: Path) -> float:
    return path.stat().st_mtime if path.exists() else 0.0


@cache
def _events(
    folder: str, h_mtime: float, t_mtime: float, min_weight: float, min_managers: int, famous: bool
) -> dict[str, list[ConsensusEvent]]:
    base = Path(folder)
    holdings = load_holdings(base / "fund_holdings.parquet")
    tickers = json.loads((base / "cusip_tickers.json").read_text()) if t_mtime else {}
    out: dict[str, list[ConsensusEvent]] = defaultdict(list)
    for c in consensus(best_idea_events(holdings, min_weight=min_weight, famous=famous), min_managers):
        ticker = tickers.get(c.cusip)
        if ticker:
            out[ticker].append(c)
    return dict(out)


def load_events(min_weight: float, min_managers: int, famous: bool) -> dict[str, list[ConsensusEvent]]:
    folder = data_dir()
    return _events(
        str(folder),
        _mtime(folder / "fund_holdings.parquet"),
        _mtime(folder / "cusip_tickers.json"),
        min_weight,
        min_managers,
        famous,
    )


class FundBestIdeas:
    name = "fund_best_ideas"
    warmup = 60
    famous = False

    def __init__(self, params: dict, events: dict[str, list[ConsensusEvent]] | None = None) -> None:
        self.params = dict(params)
        self.events = (
            events
            if events is not None
            else load_events(float(params["min_weight"]), int(params["min_managers"]), self.famous)
        )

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
        if event.implied_price <= 0 or abs(float(last.close) / event.implied_price - 1) > MAX_PRICE_GAP:
            return None
        who = ", ".join(event.managers[:3]) + (
            f" +{len(event.managers) - 3}" if len(event.managers) > 3 else ""
        )
        plan = _plan(
            symbol,
            last.close + a / 4,
            3 * a,
            Decimal(4),
            self.name,
            f"13F best idea of {len(event.managers)} manager(s): {who} "
            f"(filed {event.known_on}, avg weight {event.avg_weight:.0%})",
        )
        return Signal(plan, len(event.managers) + event.avg_weight) if plan else None


class Superinvestors(FundBestIdeas):
    name = "superinvestors"
    famous = True


def fund_symbols() -> list[str]:
    path = data_dir() / "fund_universe.txt"
    return path.read_text().split() if path.exists() else []


GRID = [{"min_weight": w, "min_managers": m} for w in (0.05, 0.10) for m in (1, 2)]
register(
    StrategySpec(
        name=FundBestIdeas.name,
        description="Big new bets (5-10%+ of portfolio, new or +20%) of concentrated 13F fund managers",
        make=FundBestIdeas,
        grid=GRID,
        default={"min_weight": 0.05, "min_managers": 1},
        max_hold_days=40,
        universe=fund_symbols,
    )
)
register(
    StrategySpec(
        name=Superinvestors.name,
        description="Same rule on famous managers (Buffett, Burry, Ackman...). Hindsight bias: not judged",
        make=Superinvestors,
        grid=[{"min_weight": w, "min_managers": 1} for w in (0.05, 0.10)],
        default={"min_weight": 0.05, "min_managers": 1},
        max_hold_days=40,
        universe=fund_symbols,
        judged=False,
    )
)
