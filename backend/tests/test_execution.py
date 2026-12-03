from datetime import UTC, datetime
from decimal import Decimal

import pytest

from tradedesk.domain.models import Bar, IntentStatus, TradePlan
from tradedesk.execution.service import ConfirmCodeMismatch, InvalidTransition


def plan(symbol="AAPL", entry="50", stop="48", target="54") -> TradePlan:
    return TradePlan(symbol=symbol, entry=Decimal(entry), stop=Decimal(stop),
                     target=Decimal(target))


def bar(symbol, o, h, l, c, day=3) -> Bar:  # noqa: E741
    return Bar(symbol=symbol, ts=datetime(2026, 12, day, 21, tzinfo=UTC),
               open=Decimal(o), high=Decimal(h), low=Decimal(l), close=Decimal(c))


def submit(container, p=None):
    svc = container.execution
    intent = svc.propose(p or plan())
    return svc.approve(intent.id, intent.confirm_code)


def test_wrong_code_does_not_approve(container):
    svc = container.execution
    intent = svc.propose(plan())
    with pytest.raises(ConfirmCodeMismatch):
        svc.approve(intent.id, "ZZZZZZ")
    assert svc.journal.get_intent(intent.id).status is IntentStatus.PENDING_APPROVAL


def test_full_winning_trade(container):
    intent = submit(container)
    assert intent.status is IntentStatus.SUBMITTED
    broker = container.broker
    broker.on_bar(bar("AAPL", "50.5", "51", "49.8", "50.9"))  # entry fills at 50
    assert container.journal.get_intent(intent.id).status is IntentStatus.FILLED
    assert broker.positions()[0].quantity == 25
    broker.on_bar(bar("AAPL", "52", "54.2", "51.5", "54", day=4))  # target hit
    closed = container.journal.get_intent(intent.id)
    assert closed.status is IntentStatus.CLOSED
    # (54 - 50) * 25 = 100, minus two commissions of 1
    assert closed.realized_pnl == Decimal("98")
    assert broker.positions() == []


def test_gap_through_stop_fills_at_open(container):
    intent = submit(container)
    broker = container.broker
    broker.on_bar(bar("AAPL", "50.5", "51", "49.8", "50.9"))
    broker.on_bar(bar("AAPL", "46", "47", "45", "46.5", day=4))  # gap below the stop
    closed = container.journal.get_intent(intent.id)
    assert closed.status is IntentStatus.CLOSED
    # (46 - 50) * 25 = -100, minus 2 commission
    assert closed.realized_pnl == Decimal("-102")


def test_stop_assumed_first_when_both_touched(container):
    intent = submit(container)
    broker = container.broker
    broker.on_bar(bar("AAPL", "50.5", "51", "49.8", "50.9"))
    broker.on_bar(bar("AAPL", "50", "55", "47", "52", day=4))
    assert container.journal.get_intent(intent.id).realized_pnl < 0


def test_risk_rechecked_at_approval(container):
    svc = container.execution
    intent = svc.propose(plan())
    container.kill_switch.turn_on("testing")
    result = svc.approve(intent.id, intent.confirm_code)
    assert result.status is IntentStatus.BLOCKED
    assert container.broker.orders() == []


def test_approval_expires(container, clock):
    svc = container.execution
    intent = svc.propose(plan())
    clock.advance(minutes=121)
    with pytest.raises(InvalidTransition):
        svc.approve(intent.id, intent.confirm_code)
    assert svc.journal.get_intent(intent.id).status is IntentStatus.EXPIRED


def test_reject(container):
    svc = container.execution
    intent = svc.propose(plan())
    assert svc.reject(intent.id, "not convinced").status is IntentStatus.REJECTED
    with pytest.raises(InvalidTransition):
        svc.approve(intent.id, intent.confirm_code)


def test_cancel_before_fill(container):
    intent = submit(container)
    cancelled = container.execution.cancel(intent.id)
    assert cancelled.status is IntentStatus.CANCELLED
    container.broker.on_bar(bar("AAPL", "49", "50", "47", "48"))
    assert container.broker.positions() == []


def test_daily_loss_turns_on_kill_switch(container):
    container.limits.max_daily_loss = Decimal("100")
    intent = submit(container)
    broker = container.broker
    broker.on_bar(bar("AAPL", "50.5", "51", "49.8", "50.9"))
    broker.on_bar(bar("AAPL", "46", "47", "45", "46.5", day=4))
    assert container.kill_switch.is_on
    blocked = container.execution.propose(plan(symbol="MSFT"))
    assert blocked.status is IntentStatus.BLOCKED
    assert container.journal.get_intent(intent.id).status is IntentStatus.CLOSED


def test_kill_switch_file(container):
    container.settings.kill_switch_file.write_text("stop")
    blocked = container.execution.propose(plan())
    assert blocked.status is IntentStatus.BLOCKED


def test_everything_is_audited(container):
    submit(container)
    types = {row["type"] for row in container.journal.audit()}
    assert {"AppStarted", "IntentProposed", "IntentStatusChanged", "BracketSubmitted"} <= types
