"""Earnings calendar (Finnhub) and its use in the approval flow."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from tradedesk.core.clock import FixedClock
from tradedesk.data.earnings import (
    EarningsLookup,
    FinnhubEarnings,
    NoEarningsCalendar,
    parse_finnhub_earnings,
)
from tradedesk.data.sources import MarketDataError, RateLimiter
from tradedesk.domain.models import IntentStatus, TradePlan

FIXTURE = (Path(__file__).parent / "fixtures" / "finnhub_earnings_aapl.json").read_text()
TODAY = date(2027, 1, 4)


class Recorder:
    def __init__(self, responses: list[str | Exception]) -> None:
        self.responses = responses
        self.calls: list[tuple[str, dict]] = []

    def __call__(self, url: str, headers: dict) -> str:
        self.calls.append((url, headers))
        r = self.responses[min(len(self.calls), len(self.responses)) - 1]
        if isinstance(r, Exception):
            raise r
        return r


def calendar(tmp_path, fetch, now=datetime(2027, 1, 4, 23, 0, tzinfo=UTC)) -> FinnhubEarnings:
    return FinnhubEarnings("secret-key", tmp_path, FixedClock(now), fetch,
                           RateLimiter(1000, 1, sleep=lambda s: None))


def test_parse_keeps_only_the_symbol():
    assert parse_finnhub_earnings(FIXTURE, "aapl") == [(date(2027, 1, 28), "amc")]
    assert parse_finnhub_earnings('{"earningsCalendar": []}', "AAPL") == []
    with pytest.raises(MarketDataError, match="Invalid API key"):
        parse_finnhub_earnings('{"error": "Invalid API key"}', "AAPL")
    with pytest.raises(MarketDataError, match="invalid JSON"):
        parse_finnhub_earnings("<html>", "AAPL")


def test_lookup_uses_header_and_caches_for_the_day(tmp_path):
    fetch = Recorder([FIXTURE])
    cal = calendar(tmp_path, fetch)
    found = cal.lookup("aapl", TODAY)
    assert found == EarningsLookup("AAPL", date(2027, 1, 28), "amc", date(2027, 2, 3), "finnhub")
    assert found.describe() == "earnings 2027-01-28 after close"
    url, headers = fetch.calls[0]
    assert "secret-key" not in url and headers == {"X-Finnhub-Token": "secret-key"}
    assert "from=2027-01-04&to=2027-02-03&symbol=AAPL" in url

    cal.lookup("AAPL", TODAY)
    assert len(fetch.calls) == 1  # same day: cached
    again = calendar(tmp_path, Recorder([]))  # a new process reads the cache file
    assert again.lookup("AAPL", TODAY).next_date == date(2027, 1, 28)
    assert "secret-key" not in (tmp_path / "earnings" / "finnhub.json").read_text()

    cal.lookup("AAPL", date(2027, 1, 5))
    assert len(fetch.calls) == 2  # new day: refreshed


def test_no_upcoming_earnings_is_known_clear(tmp_path):
    found = calendar(tmp_path, Recorder(['{"earningsCalendar": []}'])).lookup("KO", TODAY)
    assert found.known and found.next_date is None
    assert found.describe() == "no earnings before 2027-02-03"


def test_failures_are_unknown_unless_a_recent_cache_exists(tmp_path):
    down = MarketDataError("Finnhub unreachable: timeout")
    found = calendar(tmp_path, Recorder([down])).lookup("AAPL", TODAY)
    assert not found.known and "unreachable" in found.describe()

    calendar(tmp_path, Recorder([FIXTURE])).lookup("AAPL", TODAY)
    next_day = calendar(tmp_path, Recorder([down]), now=datetime(2027, 1, 5, 23, 0, tzinfo=UTC))
    assert next_day.lookup("AAPL", date(2027, 1, 5)).next_date == date(2027, 1, 28)  # 1 day old: ok
    later = calendar(tmp_path, Recorder([down]), now=datetime(2027, 1, 8, 23, 0, tzinfo=UTC))
    assert not later.lookup("AAPL", date(2027, 1, 8)).known  # 4 days old: unknown


def test_corrupt_cache_is_ignored(tmp_path):
    (tmp_path / "earnings").mkdir()
    (tmp_path / "earnings" / "finnhub.json").write_text("{not json")
    assert calendar(tmp_path, Recorder([FIXTURE])).lookup("AAPL", TODAY).known


def test_missing_key_and_no_calendar():
    with pytest.raises(MarketDataError, match="FINNHUB_API_KEY"):
        FinnhubEarnings("", Path("."))
    assert not NoEarningsCalendar().lookup("AAPL", TODAY).known


# ---- In the approval flow -----------------------------------------------------
class StubCalendar:
    def __init__(self, result=None, error: Exception | None = None) -> None:
        self.result, self.error = result, error

    def lookup(self, symbol, today):
        if self.error:
            raise self.error
        return self.result(symbol, today) if callable(self.result) else self.result


def plan() -> TradePlan:
    return TradePlan(symbol="AAPL", entry=Decimal("50"), stop=Decimal("48"), target=Decimal("54"))


def test_propose_blocks_and_records_calendar_date(container):
    # conftest clock: 2 Dec 2026 (New York)
    container.execution.earnings = StubCalendar(
        EarningsLookup("AAPL", date(2026, 12, 4), "amc", date(2027, 1, 1), "finnhub"))
    intent = container.execution.propose(plan())
    assert intent.status is IntentStatus.BLOCKED
    assert intent.plan.next_earnings == date(2026, 12, 4)
    assert "earnings in 2 days" in intent.status_reason


def test_approval_rechecks_the_calendar(container):
    svc = container.execution
    svc.earnings = StubCalendar(EarningsLookup("AAPL", None, "", date(2027, 1, 1), "finnhub"))
    intent = svc.propose(plan())
    assert intent.status is IntentStatus.PENDING_APPROVAL
    assert any(c.detail == "no earnings before 2027-01-01" for c in intent.risk.checks)

    svc.earnings = StubCalendar(EarningsLookup("AAPL", date(2026, 12, 3), "bmo", date(2027, 1, 1)))
    approved = svc.approve(intent.id, intent.confirm_code)
    assert approved.status is IntentStatus.BLOCKED  # date announced after the plan was made


def test_calendar_crash_does_not_break_proposals(container):
    container.execution.earnings = StubCalendar(error=RuntimeError("boom"))
    intent = container.execution.propose(plan())
    assert intent.status is IntentStatus.PENDING_APPROVAL
    check = next(c for c in intent.risk.checks if c.name == "earnings_blackout")
    assert check.passed and check.detail == "earnings date unknown (lookup failed) - check manually"


def test_api_earnings_endpoint(client, container):
    r = client.get("/earnings/AAPL")
    assert r.status_code == 200 and r.json()["known"] is False
    container.execution.earnings = StubCalendar(
        EarningsLookup("AAPL", date(2026, 12, 4), "amc", date(2027, 1, 1), "finnhub"))
    body = client.get("/earnings/aapl").json()
    assert body["days_away"] == 2 and body["in_blackout"] is True
    assert body["summary"] == "earnings 2026-12-04 after close"
    assert client.get("/earnings/..%2Fx").status_code in (400, 404)
    assert json.dumps(body)  # serialisable


def test_http_errors_are_told_apart(monkeypatch):
    import io
    import urllib.error

    from tradedesk.data import earnings as mod

    def raise_code(code, body):
        def opener(req, timeout):
            raise urllib.error.HTTPError(req.full_url, code, "x", {}, io.BytesIO(body))
        return opener

    monkeypatch.setattr(mod.urllib.request, "urlopen", raise_code(401, b'{"error":"Invalid API key"}'))
    with pytest.raises(MarketDataError, match="rejected the API key"):
        mod._http_get("https://finnhub.io/x", {})
    monkeypatch.setattr(mod.urllib.request, "urlopen",
                        raise_code(403, b"You don't have access to this resource."))
    with pytest.raises(MarketDataError, match=r"plan limit.*access to this resource"):
        mod._http_get("https://finnhub.io/x", {})
