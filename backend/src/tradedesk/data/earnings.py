"""Upcoming earnings dates, used by the risk engine's earnings blackout.

Source: Finnhub's earnings calendar (free plan: US, about a month ahead).
Free key at https://finnhub.io/register, set as FINNHUB_API_KEY. The key is
sent in the X-Finnhub-Token header, never in the URL.

Each symbol is looked up at most once per New York day and cached in
`{data_dir}/earnings/finnhub.json`. A lookup that fails, or a cache older than
two days, is reported as unknown. Unknown is never treated as "no earnings".
"""

from __future__ import annotations

import json
import logging
import os
import threading
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Protocol

from tradedesk.core.clock import Clock

from .sources import MarketDataError, RateLimiter

log = logging.getLogger(__name__)

FINNHUB_URL = "https://finnhub.io/api/v1/calendar/earnings?from={start}&to={end}&symbol={symbol}"
HORIZON_DAYS = 30           # the free plan covers about a month ahead
MAX_CACHE_AGE = timedelta(days=2)
HOURS = {"bmo": "before open", "amc": "after close", "dmh": "during market hours"}

Fetch = Callable[[str, dict[str, str]], str]


@dataclass(frozen=True)
class EarningsLookup:
    """What is known about a symbol's next earnings.

    `next_date` None with `known_until` set means "no earnings through known_until".
    `known_until` None means unknown (no key, lookup failed or cache too old).
    """

    symbol: str
    next_date: date | None
    hour: str = ""          # bmo / amc / dmh / "" (from Finnhub)
    known_until: date | None = None
    source: str = ""
    error: str = ""

    @property
    def known(self) -> bool:
        return self.known_until is not None

    def describe(self) -> str:
        if not self.known:
            return f"earnings date unknown ({self.error or 'no data'}) - check manually"
        if self.next_date is None:
            return f"no earnings before {self.known_until}"
        when = HOURS.get(self.hour, "")
        return f"earnings {self.next_date}{' ' + when if when else ''}"


class EarningsCalendar(Protocol):
    def lookup(self, symbol: str, today: date) -> EarningsLookup: ...


class NoEarningsCalendar:
    """Used when no provider is configured: always unknown."""

    def lookup(self, symbol: str, today: date) -> EarningsLookup:
        return EarningsLookup(symbol.upper(), None, error="FINNHUB_API_KEY not set")


def _http_get(url: str, headers: dict[str, str], timeout: float = 10) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": "TradeDesk/0.1", **headers})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:150]
        if exc.code == 401:
            raise MarketDataError("Finnhub rejected the API key (check FINNHUB_API_KEY)") from None
        if exc.code == 403:
            raise MarketDataError(f"Finnhub refused access (key or plan limit): {detail}") from None
        if exc.code == 429:
            raise MarketDataError("Finnhub rate limit reached; try again in a minute") from None
        raise MarketDataError(f"Finnhub HTTP {exc.code}") from None
    except (urllib.error.URLError, TimeoutError) as exc:
        raise MarketDataError(f"Finnhub unreachable: {exc}") from None


def parse_finnhub_earnings(text: str, symbol: str) -> list[tuple[date, str]]:
    """(date, hour) for `symbol`, oldest first."""
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise MarketDataError(f"Finnhub returned invalid JSON: {text[:100]!r}") from exc
    if not isinstance(payload, dict) or "earningsCalendar" not in payload:
        detail = payload.get("error", payload) if isinstance(payload, dict) else payload
        raise MarketDataError(f"Finnhub error: {str(detail)[:200]}")
    out = set()
    for row in payload["earningsCalendar"] or []:
        if str(row.get("symbol", "")).upper() != symbol.upper() or not row.get("date"):
            continue
        out.add((date.fromisoformat(row["date"][:10]), str(row.get("hour") or "").lower()))
    return sorted(out)


class FinnhubEarnings:
    def __init__(self, api_key: str, cache_dir: Path, clock: Clock | None = None,
                 fetch: Fetch = _http_get, limiter: RateLimiter | None = None) -> None:
        if not api_key:
            raise MarketDataError("FINNHUB_API_KEY is not set (free key from finnhub.io)")
        self._key = api_key
        self._file = Path(cache_dir) / "earnings" / "finnhub.json"
        self._clock = clock or Clock()
        self._fetch = fetch
        self._limiter = limiter or RateLimiter(max_requests=50, window=60, max_wait=60)
        self._lock = threading.Lock()
        self._cache: dict[str, dict] | None = None

    def lookup(self, symbol: str, today: date) -> EarningsLookup:
        symbol = symbol.upper()
        with self._lock:
            entry = self._load().get(symbol)
            if entry is None or entry["checked_on"] != today.isoformat():
                try:
                    entry = self._refresh(symbol, today)
                except MarketDataError as exc:
                    log.warning("earnings lookup %s failed: %s", symbol, exc)
                    return self._from_stale(symbol, entry, today, str(exc))
            return self._result(symbol, entry, today)

    def _refresh(self, symbol: str, today: date) -> dict:
        end = today + timedelta(days=HORIZON_DAYS)
        self._limiter.acquire()
        text = self._fetch(FINNHUB_URL.format(start=today.isoformat(), end=end.isoformat(),
                                              symbol=symbol),
                           {"X-Finnhub-Token": self._key})
        events = parse_finnhub_earnings(text, symbol)
        entry = {
            "checked_on": today.isoformat(),
            "fetched_at": self._clock.now().astimezone(UTC).isoformat(),
            "until": end.isoformat(),
            "events": [[d.isoformat(), h] for d, h in events],
        }
        cache = self._load()
        cache[symbol] = entry
        self._save(cache)
        return entry

    def _from_stale(self, symbol: str, entry: dict | None, today: date, error: str) -> EarningsLookup:
        if entry is not None:
            fetched = datetime.fromisoformat(entry["fetched_at"])
            if self._clock.now() - fetched <= MAX_CACHE_AGE:
                return self._result(symbol, entry, today)
        return EarningsLookup(symbol, None, error=error, source="finnhub")

    @staticmethod
    def _result(symbol: str, entry: dict, today: date) -> EarningsLookup:
        until = date.fromisoformat(entry["until"])
        upcoming = [(date.fromisoformat(d), h) for d, h in entry["events"]
                    if date.fromisoformat(d) >= today]
        if upcoming:
            d, h = upcoming[0]
            return EarningsLookup(symbol, d, h, until, "finnhub")
        if until < today:
            return EarningsLookup(symbol, None, error="cached calendar expired", source="finnhub")
        return EarningsLookup(symbol, None, "", until, "finnhub")

    def _load(self) -> dict[str, dict]:
        if self._cache is None:
            try:
                self._cache = json.loads(self._file.read_text()) if self._file.exists() else {}
            except (OSError, json.JSONDecodeError) as exc:
                log.warning("earnings cache unreadable, starting fresh: %s", exc)
                self._cache = {}
        return self._cache

    def _save(self, cache: dict[str, dict]) -> None:
        self._file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._file.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(cache, indent=1, sort_keys=True))
        os.replace(tmp, self._file)
