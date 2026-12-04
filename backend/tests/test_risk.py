from datetime import date, timedelta
from decimal import Decimal

import pytest
from pydantic import ValidationError

from tradedesk.domain.models import AccountSnapshot, IntentStatus, TradePlan
from tradedesk.risk.engine import RiskContext, RiskEngine

TODAY = date(2026, 12, 2)


def account(cash="10000", equity="10000", pnl="0") -> AccountSnapshot:
    return AccountSnapshot(equity=Decimal(equity), cash=Decimal(cash),
                           realized_pnl_today=Decimal(pnl))


def plan(**kw) -> TradePlan:
    base = dict(symbol="aapl", entry=Decimal("50"), stop=Decimal("48"), target=Decimal("54"))
    base.update(kw)
    return TradePlan(**base)


def failed(decision) -> set[str]:
    return {c.name for c in decision.failures}


def test_sizes_by_max_loss(limits):
    d = RiskEngine(limits).evaluate(plan(), RiskContext(account=account(), today=TODAY))
    assert d.passed, d.summary()
    assert d.quantity == 25  # 50 / (50 - 48)
    assert d.risk_amount == Decimal("50")


def test_sizes_capped_by_position_pct(limits):
    # risk sizing allows 50 shares, 20% of 10k / 100 = 20 shares
    p = plan(entry=Decimal("100"), stop=Decimal("99"), target=Decimal("103"))
    d = RiskEngine(limits).evaluate(p, RiskContext(account=account(), today=TODAY))
    assert d.quantity == 20


def test_symbol_is_normalised():
    assert plan().symbol == "AAPL"


def test_rejects_inverted_prices():
    with pytest.raises(ValidationError):
        plan(stop=Decimal("51"))


def test_blocks_low_reward_risk(limits):
    d = RiskEngine(limits).evaluate(plan(target=Decimal("52")),
                                    RiskContext(account=account(), today=TODAY))
    assert "reward_risk" in failed(d)


def test_blocks_near_earnings(limits):
    d = RiskEngine(limits).evaluate(plan(next_earnings=TODAY + timedelta(days=2)),
                                    RiskContext(account=account(), today=TODAY))
    assert "earnings_blackout" in failed(d)


def test_allows_after_earnings_window(limits):
    d = RiskEngine(limits).evaluate(plan(next_earnings=TODAY + timedelta(days=10)),
                                    RiskContext(account=account(), today=TODAY))
    assert d.passed


def test_blocks_when_kill_switch_on(limits):
    ctx = RiskContext(account=account(), today=TODAY, kill_switch_on=True, kill_switch_reason="x")
    assert "kill_switch" in failed(RiskEngine(limits).evaluate(plan(), ctx))


def test_blocks_after_daily_loss(limits):
    ctx = RiskContext(account=account(pnl="-150"), today=TODAY)
    assert "daily_loss" in failed(RiskEngine(limits).evaluate(plan(), ctx))


def test_blocks_when_not_enough_cash_for_one_share(limits):
    ctx = RiskContext(account=account(cash="10"), today=TODAY)
    assert "size_at_least_one" in failed(RiskEngine(limits).evaluate(plan(), ctx))


def test_blocks_too_many_trades_today(limits):
    ctx = RiskContext(account=account(), today=TODAY, approvals_today=3)
    assert "max_trades_per_day" in failed(RiskEngine(limits).evaluate(plan(), ctx))


def test_blocks_duplicate_and_max_open(limits, container):
    svc = container.execution
    first = svc.propose(plan(symbol="AAPL"))
    assert first.status is IntentStatus.PENDING_APPROVAL
    dup = svc.propose(plan(symbol="AAPL"))
    assert dup.status is IntentStatus.BLOCKED
    assert "no_duplicate_symbol" in failed(dup.risk)
    svc.propose(plan(symbol="MSFT"))
    svc.propose(plan(symbol="NVDA"))
    fourth = svc.propose(plan(symbol="AMZN"))
    assert "max_open_positions" in failed(fourth.risk)


def test_blocked_symbols(limits):
    limits.blocked_symbols = ["GME"]
    d = RiskEngine(limits).evaluate(plan(symbol="GME"), RiskContext(account=account(), today=TODAY))
    assert "symbol_not_blocked" in failed(d)


# ---- Earnings from the calendar (RiskContext) ----------------------------------
def test_calendar_date_in_blackout_blocks(limits):
    ctx = RiskContext(account=account(), today=TODAY, earnings_date=TODAY + timedelta(days=1),
                      earnings_known_until=TODAY + timedelta(days=30))
    d = RiskEngine(limits).evaluate(plan(), ctx)
    assert "earnings_blackout" in failed(d)
    assert "earnings in 1 days on 2026-12-03" in d.summary()


def test_nearest_date_wins_so_calendar_can_only_tighten(limits):
    # plan says 10 days away (would pass); calendar says 2 days -> blocked
    ctx = RiskContext(account=account(), today=TODAY, earnings_date=TODAY + timedelta(days=2))
    d = RiskEngine(limits).evaluate(plan(next_earnings=TODAY + timedelta(days=10)), ctx)
    assert "earnings_blackout" in failed(d)
    # calendar says 20 days, plan says today -> still blocked
    ctx = RiskContext(account=account(), today=TODAY, earnings_date=TODAY + timedelta(days=20))
    assert "earnings_blackout" in failed(RiskEngine(limits).evaluate(plan(next_earnings=TODAY), ctx))


def test_known_clear_and_unknown_messages(limits):
    clear = RiskContext(account=account(), today=TODAY, earnings_known_until=TODAY + timedelta(days=30))
    check = next(c for c in RiskEngine(limits).evaluate(plan(), clear).checks
                 if c.name == "earnings_blackout")
    assert check.passed and check.detail == "no earnings before 2027-01-01"

    unknown = RiskContext(account=account(), today=TODAY, earnings_note="Finnhub unreachable")
    check = next(c for c in RiskEngine(limits).evaluate(plan(), unknown).checks
                 if c.name == "earnings_blackout")
    assert check.passed and check.detail == "earnings date unknown (Finnhub unreachable) - check manually"
    # an expired "known until" is treated as unknown
    stale = RiskContext(account=account(), today=TODAY, earnings_known_until=TODAY - timedelta(days=1))
    check = next(c for c in RiskEngine(limits).evaluate(plan(), stale).checks
                 if c.name == "earnings_blackout")
    assert "unknown" in check.detail
