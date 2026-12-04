"""Tiingo end-of-day prices: free multi-year adjusted daily history for research.

Free account: https://www.tiingo.com (API token under Account > API). The free
tier allows about 50 requests an hour and 1,000 a day; one request fetches a
symbol's whole history. Bars are split- and dividend-adjusted and marked
`source="research"`. They are for backtests only and are never used for orders.

The token is sent in the Authorization header, never in the URL, so it does
not end up in logs.
"""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import date
from decimal import Decimal

from tradedesk.domain.models import Bar

from .calendar import UsEquityCalendar
from .sources import DAILY, SOURCE_RESEARCH, MarketDataError, RateLimiter

log = logging.getLogger(__name__)

TIINGO_URL = ("https://api.tiingo.com/tiingo/daily/{ticker}/prices"
              "?startDate={start}&endDate={end}&format=json&resampleFreq=daily")

Fetch = Callable[[str, dict[str, str]], str]


def _http_get(url: str, headers: dict[str, str], timeout: float = 30) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": "TradeDesk/0.1", **headers})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:200]
        if exc.code in (401, 403):
            raise MarketDataError("Tiingo rejected the API token (check TIINGO_API_KEY)") from None
        if exc.code == 404:
            raise MarketDataError(f"Tiingo does not know this symbol: {detail}") from None
        if exc.code == 429:
            raise MarketDataError("Tiingo request quota used up; try again later") from None
        raise MarketDataError(f"Tiingo HTTP {exc.code}: {detail}") from None
    except (urllib.error.URLError, TimeoutError) as exc:
        raise MarketDataError(f"Tiingo unreachable: {exc}") from None


def tiingo_ticker(symbol: str) -> str:
    """Tiingo writes share classes with a dash: BRK.B -> BRK-B."""
    return symbol.upper().replace(".", "-")


def parse_tiingo_json(text: str, symbol: str, calendar: UsEquityCalendar) -> list[Bar]:
    try:
        rows = json.loads(text)
    except json.JSONDecodeError as exc:
        raise MarketDataError(f"Tiingo returned invalid JSON: {text[:100]!r}") from exc
    if isinstance(rows, dict):  # error payloads are objects, e.g. {"detail": "..."}
        raise MarketDataError(f"Tiingo error: {rows.get('detail', rows)}")
    if isinstance(rows, str):  # quota messages arrive as a bare string
        raise MarketDataError(f"Tiingo error: {rows[:200]}")
    bars = []
    for r in rows:
        day = date.fromisoformat(r["date"][:10])
        bars.append(Bar(
            symbol=symbol.upper(), ts=calendar.session_close(day),
            open=Decimal(str(r["adjOpen"])), high=Decimal(str(r["adjHigh"])),
            low=Decimal(str(r["adjLow"])), close=Decimal(str(r["adjClose"])),
            volume=int(r.get("adjVolume") or 0), interval=DAILY, source=SOURCE_RESEARCH,
        ))
    bars.sort(key=lambda b: b.ts)
    return bars


class TiingoSource:
    name = SOURCE_RESEARCH

    def __init__(self, api_key: str, calendar: UsEquityCalendar | None = None,
                 fetch: Fetch = _http_get, limiter: RateLimiter | None = None) -> None:
        if not api_key:
            raise MarketDataError("TIINGO_API_KEY is not set (free token from tiingo.com)")
        self._key = api_key
        self._calendar = calendar or UsEquityCalendar()
        self._fetch = fetch
        # ~50/hour on the free plan; refuse rather than sleep for most of an hour
        self._limiter = limiter or RateLimiter(max_requests=45, window=3600, max_wait=60)

    def bars(self, symbol: str, interval: str, start: date, end: date) -> list[Bar]:
        if interval != DAILY:
            raise MarketDataError("Tiingo (free) provides daily bars only; use IBKR for hourly")
        self._limiter.acquire()
        url = TIINGO_URL.format(ticker=tiingo_ticker(symbol), start=start.isoformat(),
                                end=end.isoformat())
        text = self._fetch(url, {"Authorization": f"Token {self._key}",
                                 "Content-Type": "application/json"})
        return parse_tiingo_json(text, symbol, self._calendar)
