"""Market data: calendar, bar store, quality checks, sources and the update service."""

from __future__ import annotations

import csv
import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from ib_async import BarData

from tests.fakes.fake_ib import FakeIB
from tradedesk.brokers.ibkr.session import InlineSession
from tradedesk.core.clock import FixedClock
from tradedesk.data.calendar import UsEquityCalendar, holidays, session_date
from tradedesk.data.ibkr_history import IbkrHistory
from tradedesk.data.quality import check_bars
from tradedesk.data.service import MarketDataService
from tradedesk.data.sources import MarketDataError, RateLimiter
from tradedesk.data.store import BarStore
from tradedesk.data.tiingo import TiingoSource, parse_tiingo_json, tiingo_ticker
from tradedesk.domain.models import Bar

FIXTURES = Path(__file__).parent / "fixtures"
CAL = UsEquityCalendar()


def load_csv_bars(name: str = "aapl_daily_2026-11.csv", source: str = "ibkr") -> list[Bar]:
    with open(FIXTURES / name, newline="") as fh:
        return [
            Bar(symbol="AAPL", ts=CAL.session_close(date.fromisoformat(r["date"])),
                open=Decimal(r["open"]), high=Decimal(r["high"]), low=Decimal(r["low"]),
                close=Decimal(r["close"]), volume=int(r["volume"]), interval="1d", source=source)
            for r in csv.DictReader(fh)
        ]


# ---------------------------------------------------------------- calendar

def test_nyse_holidays_2026():
    assert sorted(holidays(2026)) == [
        date(2026, 1, 1), date(2026, 1, 19), date(2026, 2, 16), date(2026, 4, 3),
        date(2026, 5, 25), date(2026, 6, 19), date(2026, 7, 3), date(2026, 9, 7),
        date(2026, 11, 26), date(2026, 12, 25),
    ]


def test_holiday_edge_cases():
    assert date(2024, 3, 29) in holidays(2024)          # Good Friday
    assert date(2025, 1, 9) in holidays(2025)           # Carter national day of mourning
    assert date(2021, 12, 31) not in holidays(2021)     # Saturday New Year: no Friday closure
    assert date(2022, 6, 20) in holidays(2022)          # Juneteenth on Sunday -> Monday
    assert date(2021, 6, 18) not in holidays(2021)      # Juneteenth not observed before 2022
    assert date(2027, 12, 24) in holidays(2027)         # Christmas on Saturday -> Friday


def test_session_close_handles_daylight_saving():
    assert CAL.session_close(date(2026, 7, 1)) == datetime(2026, 7, 1, 20, 0, tzinfo=UTC)
    assert CAL.session_close(date(2026, 12, 1)) == datetime(2026, 12, 1, 21, 0, tzinfo=UTC)


def test_last_completed_session():
    # Friday 4 Dec 2026 22:15 Dublin = 17:15 New York: Friday's session is complete
    assert CAL.last_completed_session(datetime(2026, 12, 4, 22, 15, tzinfo=UTC)) == date(2026, 12, 4)
    # 20:00 UTC = 15:00 New York, session still open: previous day
    assert CAL.last_completed_session(datetime(2026, 12, 4, 20, 0, tzinfo=UTC)) == date(2026, 12, 3)
    # Sunday -> Friday; day after Thanksgiving holiday -> Wednesday
    assert CAL.last_completed_session(datetime(2026, 12, 6, 12, 0, tzinfo=UTC)) == date(2026, 12, 4)
    assert CAL.last_completed_session(datetime(2026, 11, 27, 3, 0, tzinfo=UTC)) == date(2026, 11, 25)


# ---------------------------------------------------------------- store

def test_store_round_trip_keeps_decimals_and_utc(tmp_path):
    store = BarStore(tmp_path)
    bars = load_csv_bars()
    assert store.upsert("aapl", "1d", "ibkr", bars) == len(bars)
    back = store.read("AAPL", "1d", "ibkr")
    assert [b.close for b in back] == [b.close for b in bars]
    assert all(isinstance(b.close, Decimal) for b in back)
    assert back[0].ts == bars[0].ts and back[0].ts.utcoffset() == timedelta(0)
    assert (tmp_path / "bars" / "ibkr" / "1d" / "AAPL.parquet").exists()
    assert not list(tmp_path.rglob("*.tmp"))


def test_store_upsert_replaces_by_timestamp_and_reports_changes(tmp_path):
    store = BarStore(tmp_path)
    bars = load_csv_bars()
    store.upsert("AAPL", "1d", "ibkr", bars)
    assert store.upsert("AAPL", "1d", "ibkr", bars[-3:]) == 0  # identical: nothing written
    fixed = bars[-1].model_copy(update={"close": bars[-1].close + 1})
    assert store.upsert("AAPL", "1d", "ibkr", [fixed]) == 1
    back = store.read("AAPL", "1d", "ibkr")
    assert len(back) == len(bars) and back[-1].close == fixed.close


def test_store_read_filters_by_session_date_and_keeps_sources_apart(tmp_path):
    store = BarStore(tmp_path)
    store.upsert("AAPL", "1d", "ibkr", load_csv_bars())
    week = store.read("AAPL", "1d", "ibkr", date(2026, 11, 9), date(2026, 11, 13))
    assert [session_date(b.ts).day for b in week] == [9, 10, 11, 12, 13]
    assert store.read("AAPL", "1d", "research") == []
    with pytest.raises(MarketDataError):
        store.upsert("AAPL", "1d", "research", load_csv_bars()[:1])  # bars say source=ibkr


def test_store_rejects_unsafe_names(tmp_path):
    store = BarStore(tmp_path)
    for symbol in ("../etc", "A/B", "", "a" * 30):
        with pytest.raises(MarketDataError):
            store.path(symbol, "1d", "ibkr")
    with pytest.raises(MarketDataError):
        store.path("AAPL", "5m", "ibkr")


def test_store_rounds_long_decimals(tmp_path):
    store = BarStore(tmp_path)
    bar = load_csv_bars()[0].model_copy(update={"close": Decimal("226.0512345678")})
    store.upsert("AAPL", "1d", "ibkr", [bar])
    assert store.read("AAPL", "1d", "ibkr")[0].close == Decimal("226.051235")


# ---------------------------------------------------------------- quality

def test_quality_clean_fixture_passes():
    report = check_bars("AAPL", "1d", load_csv_bars(), CAL)
    assert report.ok, report.summary()
    assert report.bars == 20  # November 2026 has 20 sessions (Thanksgiving closed)


def test_quality_flags_bad_bars_gaps_and_holidays():
    bars = load_csv_bars()
    broken = bars[:3] + bars[4:]  # drop 5 Nov
    broken[0] = broken[0].model_copy(update={"high": broken[0].open - 1})
    broken[1] = broken[1].model_copy(update={"volume": -5})
    thanksgiving = broken[2].model_copy(update={"ts": CAL.session_close(date(2026, 11, 26))})
    report = check_bars("AAPL", "1d", [*broken, thanksgiving, broken[5]], CAL)
    kinds = {(i.kind, i.day) for i in report.issues}
    assert ("bad_ohlc", date(2026, 11, 2)) in kinds
    assert ("bad_volume", date(2026, 11, 3)) in kinds
    assert ("missing_day", date(2026, 11, 5)) in kinds
    assert ("non_trading_day", date(2026, 11, 26)) in kinds
    assert any(i.kind == "duplicate" for i in report.issues)
    assert not report.ok and "issue" in report.summary()


# ---------------------------------------------------------------- rate limiter

def test_rate_limiter_waits_then_refuses_long_waits():
    t = [0.0]
    slept: list[float] = []

    def sleep(s: float) -> None:
        slept.append(s)
        t[0] += s

    limiter = RateLimiter(2, window=10, max_wait=5, now=lambda: t[0], sleep=sleep)
    limiter.acquire()
    limiter.acquire()
    t[0] = 6.0
    limiter.acquire()  # window full: waits 4 s, until the first two expire
    assert slept == [4.0] and t[0] == 10.0
    limiter.acquire()  # second slot of the new window
    with pytest.raises(MarketDataError, match="limit"):
        limiter.acquire()  # would need 10 s > max_wait


# ---------------------------------------------------------------- tiingo

def test_tiingo_parses_adjusted_prices_oldest_first():
    bars = parse_tiingo_json((FIXTURES / "tiingo_aapl.json").read_text(), "aapl", CAL)
    assert [session_date(b.ts) for b in bars] == [date(2026, 11, 25), date(2026, 11, 27),
                                                 date(2026, 11, 30)]
    assert bars[0].close == Decimal("233.5512345678")  # adjClose, not close
    assert bars[0].ts == datetime(2026, 11, 25, 21, 0, tzinfo=UTC)
    assert {b.source for b in bars} == {"research"} and bars[0].symbol == "AAPL"


def test_tiingo_sends_token_in_header_not_url():
    calls: list[tuple[str, dict]] = []

    def fetch(url: str, headers: dict) -> str:
        calls.append((url, headers))
        return (FIXTURES / "tiingo_aapl.json").read_text()

    source = TiingoSource("secret-token", CAL, fetch=fetch)
    bars = source.bars("BRK.B", "1d", date(2026, 11, 1), date(2026, 11, 30))
    url, headers = calls[0]
    assert "secret-token" not in url and headers["Authorization"] == "Token secret-token"
    assert "/daily/BRK-B/prices?startDate=2026-11-01&endDate=2026-11-30" in url
    assert len(bars) == 3 and tiingo_ticker("brk.b") == "BRK-B"


def test_tiingo_errors():
    with pytest.raises(MarketDataError, match="TIINGO_API_KEY"):
        TiingoSource("", CAL)
    with pytest.raises(MarketDataError, match="daily"):
        TiingoSource("k", CAL, fetch=lambda u, h: "[]").bars("AAPL", "1h", date(2026, 1, 1),
                                                            date(2026, 1, 2))
    with pytest.raises(MarketDataError, match="not found"):
        parse_tiingo_json(json.dumps({"detail": "not found"}), "X", CAL)
    with pytest.raises(MarketDataError, match="allocation"):
        parse_tiingo_json(json.dumps("You have run over your hourly request allocation"), "X", CAL)


# ---------------------------------------------------------------- IBKR history

def _ib_with_history() -> tuple[FakeIB, IbkrHistory]:
    ib = FakeIB()
    ib.connected = True
    ib.history[("AAPL", "1 day")] = [
        BarData(date=date(2026, 11, d), open=230.0, high=232.5, low=229.1, close=231.25,
                volume=40_000_000) for d in (24, 25, 27, 30)
    ]
    ib.history[("AAPL", "1 hour")] = [
        BarData(date=datetime(2026, 11, 30, 14, 30, tzinfo=UTC), open=230.0, high=231.0,
                low=229.5, close=230.5, volume=5_000_000),  # 09:30-10:00 NY
        BarData(date=datetime(2026, 11, 30, 20, 0, tzinfo=UTC), open=231.0, high=231.4,
                low=230.8, close=231.2, volume=6_000_000),  # 15:00-16:00 NY
    ]
    clock = FixedClock(datetime(2026, 12, 4, 22, 15, tzinfo=UTC))
    limiter = RateLimiter(1000, 1, sleep=lambda s: None)
    return ib, IbkrHistory(InlineSession(ib), CAL, clock, limiter)


def test_ibkr_daily_bars_use_session_close_and_filter_range():
    ib, source = _ib_with_history()
    bars = source.bars("aapl", "1d", date(2026, 11, 25), date(2026, 11, 30))
    assert [session_date(b.ts).day for b in bars] == [25, 27, 30]
    assert bars[0].ts == datetime(2026, 11, 25, 21, 0, tzinfo=UTC)
    assert bars[0].close == Decimal("231.25") and bars[0].source == "ibkr"
    req = ib.history_requests[0]
    assert req["what"] == "TRADES" and req["rth"] is True and req["duration"] == "6 D"
    assert req["format"] == 2
    assert req["end"] == datetime(2026, 12, 1, 5, 0, tzinfo=UTC)  # midnight NY after the end day


def test_ibkr_hourly_bars_are_stamped_when_they_end_and_chunked():
    ib, source = _ib_with_history()
    bars = source.bars("AAPL", "1h", date(2026, 9, 1), date(2026, 11, 30))
    assert [b.ts for b in bars] == [datetime(2026, 11, 30, 15, 0, tzinfo=UTC),
                                    datetime(2026, 11, 30, 21, 0, tzinfo=UTC)]
    assert len(ib.history_requests) == 4  # 91 days in 30-day chunks
    assert all(r["duration"].endswith(" D") for r in ib.history_requests)


def test_ibkr_history_requires_connection_and_known_symbol():
    ib, source = _ib_with_history()
    with pytest.raises(MarketDataError, match="NOPE"):
        source.bars("NOPE", "1d", date(2026, 11, 1), date(2026, 11, 30))
    ib.connected = False
    with pytest.raises(MarketDataError, match="not connected"):
        source.bars("AAPL", "1d", date(2026, 11, 1), date(2026, 11, 30))


def test_ibkr_long_daily_range_uses_years():
    ib, source = _ib_with_history()
    source.bars("AAPL", "1d", date(2016, 12, 1), date(2026, 11, 30))
    assert ib.history_requests[0]["duration"] == "11 Y"


# ---------------------------------------------------------------- service

class FakeSource:
    name = "ibkr"

    def __init__(self, bars: list[Bar], error: str | None = None) -> None:
        self._bars, self.error = bars, error
        self.calls: list[tuple] = []

    def bars(self, symbol, interval, start, end):
        self.calls.append((symbol, interval, start, end))
        if self.error:
            raise MarketDataError(self.error)
        return [b for b in self._bars if start <= session_date(b.ts) <= end]


def _service(tmp_path, source: FakeSource, now: datetime) -> MarketDataService:
    return MarketDataService(BarStore(tmp_path), {"ibkr": source}, CAL, FixedClock(now))


def test_service_first_run_then_incremental(tmp_path):
    source = FakeSource(load_csv_bars())
    svc = _service(tmp_path, source, datetime(2026, 12, 1, 3, 0, tzinfo=UTC))  # Mon night NY
    first = svc.update("aapl", start=date(2026, 11, 1))
    assert first.ok and first.written == 20 and first.end == date(2026, 11, 30)
    again = svc.update("AAPL")
    assert again.start is None and "up to date" in again.summary()
    assert len(source.calls) == 1

    svc.clock = FixedClock(datetime(2026, 12, 3, 3, 0, tzinfo=UTC))  # two sessions later
    svc.update("AAPL")
    _, _, start, end = source.calls[-1]
    assert end == date(2026, 12, 2)
    assert start == date(2026, 11, 20)  # re-reads the last 5 sessions for corrections


def test_service_never_stores_unfinished_session_or_future_end(tmp_path):
    bars = load_csv_bars()
    source = FakeSource(bars)
    # 30 Nov, 15:00 New York: the 30 Nov session is still trading
    svc = _service(tmp_path, source, datetime(2026, 11, 30, 20, 0, tzinfo=UTC))
    result = svc.update("AAPL", start=date(2026, 11, 1), end=date(2026, 12, 31))
    assert result.end == date(2026, 11, 27)
    assert session_date(svc.bars("AAPL")[-1].ts) == date(2026, 11, 27)


def test_service_reports_source_errors_and_quality(tmp_path):
    svc = _service(tmp_path, FakeSource([], error="IBKR is not connected"),
                   datetime(2026, 12, 1, 3, 0, tzinfo=UTC))
    failed = svc.update("AAPL", start=date(2026, 11, 1))
    assert not failed.ok and "not connected" in failed.summary()
    assert svc.update("AAPL", source="research").error == "source 'research' is not configured"

    bars = load_csv_bars()
    gappy = FakeSource(bars[:5] + bars[6:])
    svc = _service(tmp_path, gappy, datetime(2026, 12, 1, 3, 0, tzinfo=UTC))
    result = svc.update("AAPL", start=date(2026, 11, 1))
    assert not result.ok and result.written == 19
    assert [i.kind for i in result.report.issues] == ["missing_day"]
    assert not svc.check("AAPL").ok


def test_service_refetches_whole_research_range(tmp_path):
    research = load_csv_bars(source="research")
    source = FakeSource(research)
    source.name = "research"
    svc = MarketDataService(BarStore(tmp_path), {"research": source}, CAL,
                            FixedClock(datetime(2026, 11, 28, 3, 0, tzinfo=UTC)))
    svc.update("AAPL", source="research", start=date(2026, 11, 1))
    svc.clock = FixedClock(datetime(2026, 12, 1, 3, 0, tzinfo=UTC))
    svc.update("AAPL", source="research")
    assert source.calls[-1][2] == date(2026, 11, 2)  # from the first stored bar: adjusted history


# ---------------------------------------------------------------- API

def test_api_bars_endpoints(client, container, tmp_path):
    container.market_data.store.upsert("AAPL", "1d", "ibkr", load_csv_bars())
    resp = client.get("/bars/aapl", params={"start": "2026-11-23", "limit": 3})
    assert resp.status_code == 200
    body = resp.json()
    assert body["count"] == 3 and body["bars"][-1]["close"] == "227.850000"
    assert client.get("/bars/AAPL", params={"interval": "5m"}).status_code == 400
    assert client.get("/bars/..%2Fx").status_code in (400, 404)

    # sim broker: no IBKR source configured -> error result, not a crash
    resp = client.post("/bars/AAPL/update", json={})
    assert resp.status_code == 200 and resp.json()["ok"] is False


def test_service_reports_invalid_symbols_instead_of_crashing(tmp_path):
    svc = _service(tmp_path, FakeSource([]), datetime(2026, 12, 1, 3, 0, tzinfo=UTC))
    result = svc.update("(CALX)")
    assert not result.ok and "Invalid symbol" in result.summary()


def test_store_refuses_absurd_prices_and_service_skips_them(tmp_path):
    bars = load_csv_bars()
    junk = bars[0].model_copy(update={"open": Decimal("4e12"), "high": Decimal("5e12")})
    with pytest.raises(MarketDataError, match="reverse splits"):
        BarStore(tmp_path).upsert("AAPL", "1d", "ibkr", [junk, *bars[1:]])
    assert BarStore(tmp_path).read("AAPL", "1d", "ibkr") == []  # nothing half-written

    svc = _service(tmp_path, FakeSource([junk, *bars[1:]]), datetime(2026, 12, 1, 3, 0, tzinfo=UTC))
    result = svc.update("AAPL", start=date(2026, 11, 1))
    assert not result.ok and "reverse splits" in result.summary()
