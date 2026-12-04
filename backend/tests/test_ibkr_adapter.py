from datetime import UTC, datetime
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from ib_async import Order, OrderStatus, Stock, Trade

from tests.conftest import TOKEN
from tests.fakes.fake_ib import FakeIB
from tradedesk.api.app import create_app
from tradedesk.api.container import Container
from tradedesk.brokers.ibkr.adapter import IbkrBroker, order_ref, parse_ref
from tradedesk.brokers.ibkr.guards import IbkrGuardError, check_accounts, check_port, mask_account
from tradedesk.brokers.ibkr.session import IbkrSession, InlineSession
from tradedesk.config import BrokerKind, Settings, TradingMode
from tradedesk.core.events import EventBus
from tradedesk.data.ibkr_history import IbkrHistory
from tradedesk.data.service import MarketDataService
from tradedesk.data.store import BarStore
from tradedesk.domain.models import IntentStatus, OrderKind, TradePlan
from tradedesk.execution.broker import BrokerError
from tradedesk.execution.service import ExecutionService
from tradedesk.journal.store import Journal
from tradedesk.risk.engine import RiskEngine
from tradedesk.safety.killswitch import KillSwitch


# ---- Guards -------------------------------------------------------------------
@pytest.mark.parametrize("port", [4001, 7496])
def test_live_ports_refused(port):
    with pytest.raises(IbkrGuardError, match="LIVE"):
        check_port(port, TradingMode.PAPER)


def test_unknown_port_refused():
    with pytest.raises(IbkrGuardError):
        check_port(5000, TradingMode.PAPER)


def test_live_mode_refused():
    with pytest.raises(IbkrGuardError):
        check_port(4002, TradingMode.LIVE)


def test_paper_ports_allowed():
    check_port(4002, TradingMode.PAPER)
    check_port(7497, TradingMode.PAPER)


def test_live_account_refused():
    with pytest.raises(IbkrGuardError, match="non-paper"):
        check_accounts(["U7654321"])


def test_mixed_accounts_refused():
    with pytest.raises(IbkrGuardError):
        check_accounts(["DU1234567", "U7654321"])


def test_several_paper_accounts_need_setting():
    with pytest.raises(IbkrGuardError, match="IBKR_ACCOUNT"):
        check_accounts(["DU1111111", "DU2222222"])
    assert check_accounts(["DU1111111", "DU2222222"], "DU2222222") == "DU2222222"


def test_account_is_masked():
    assert mask_account("DU1234567") == "DU***567"


def test_order_ref_round_trip():
    assert parse_ref(order_ref("int_abc", OrderKind.STOP)) == ("int_abc", OrderKind.STOP)
    assert parse_ref("someone-else") is None
    assert parse_ref("td:int_abc:WRONG") is None


# ---- Fixtures -----------------------------------------------------------------
@pytest.fixture
def ib_settings(tmp_path) -> Settings:
    return Settings(TRADEDESK_API_TOKEN=TOKEN, TRADEDESK_DATA_DIR=tmp_path, _env_file=None,
                    broker=BrokerKind.IBKR, ibkr_port=4002)


@pytest.fixture
def fake_ib() -> FakeIB:
    return FakeIB()


@pytest.fixture
def ib_container(ib_settings, limits, clock, fake_ib) -> Container:
    bus = EventBus()
    journal = Journal(ib_settings.database_url)
    bus.subscribe("*", journal.record)
    kill = KillSwitch(ib_settings.kill_switch_file, bus)
    broker = IbkrBroker(InlineSession(fake_ib), ib_settings, bus, clock,
                        known_intent=lambda i: journal.get_intent(i) is not None)
    broker.connect()
    execution = ExecutionService(settings=ib_settings, limits=limits, risk=RiskEngine(limits),
                                 broker=broker, journal=journal, bus=bus, kill_switch=kill, clock=clock)
    market_data = MarketDataService(BarStore(ib_settings.data_dir),
                                    {"ibkr": IbkrHistory(broker._session, clock=clock)}, clock=clock)
    return Container(ib_settings, limits, clock, bus, journal, kill, broker, execution, market_data)


def plan(symbol="AAPL") -> TradePlan:
    return TradePlan(symbol=symbol, entry=Decimal("50"), stop=Decimal("48"), target=Decimal("54"))


def submitted(c: Container, symbol="AAPL"):
    intent = c.execution.propose(plan(symbol))
    return c.execution.approve(intent.id, intent.confirm_code)


# ---- Connection ----------------------------------------------------------------
def test_connect_uses_paper_settings_and_requests_pnl(ib_container, fake_ib):
    call = fake_ib.connect_calls[0]
    assert call["port"] == 4002 and call["host"] == "127.0.0.1" and call["readonly"] is False
    assert fake_ib.pnl_requests == ["DU1234567"]
    audit = ib_container.journal.audit()
    connected = next(r for r in audit if r["type"] == "BrokerConnected")
    assert connected["payload"]["account"] == "DU***567"  # never the full account number


def test_connect_refuses_live_login(ib_settings, clock):
    fake = FakeIB(accounts=["U7654321"])
    fake.values = []
    broker = IbkrBroker(InlineSession(fake), ib_settings, EventBus(), clock)
    with pytest.raises(IbkrGuardError):
        broker.connect()
    assert fake.connected is False
    with pytest.raises(IbkrGuardError):  # stays refused; no automatic retry
        broker.account()


def test_connect_failure_is_broker_error(ib_settings, clock):
    fake = FakeIB()
    fake.fail_connect = True
    broker = IbkrBroker(InlineSession(fake), ib_settings, EventBus(), clock)
    with pytest.raises(BrokerError, match="Cannot connect"):
        broker.connect()


def test_calls_fail_fast_while_disconnected(ib_container, fake_ib):
    fake_ib.connected = False
    fake_ib.fail_connect = True
    with pytest.raises(BrokerError):
        ib_container.broker.account()
    attempts = len(fake_ib.connect_calls)
    with pytest.raises(BrokerError, match="not connected"):  # backoff: no new attempt yet
        ib_container.broker.account()
    assert len(fake_ib.connect_calls) == attempts


# ---- Account ------------------------------------------------------------------
def test_account_converts_eur_base_to_usd(ib_container, fake_ib):
    acct = ib_container.broker.account()
    assert acct.currency == "USD"
    assert acct.equity == Decimal("10000.00")  # 9200 EUR / 0.92
    assert acct.cash == Decimal("5000")  # USD ledger only
    assert acct.realized_pnl_today == Decimal("0.00")  # IB value NaN -> local figure


def test_account_uses_worse_of_ib_and_local_pnl(ib_container, fake_ib):
    fake_ib.realized_pnl = -46.0  # EUR
    assert ib_container.broker.account().realized_pnl_today == Decimal("-50.00")


# ---- Orders -------------------------------------------------------------------
def test_bracket_order_construction(ib_container, fake_ib):
    intent = submitted(ib_container)
    assert intent.status is IntentStatus.SUBMITTED
    parent, target, stop = fake_ib.placed
    assert parent.order.orderType == "LMT" and parent.order.action == "BUY"
    assert parent.order.lmtPrice == 50.0 and parent.order.totalQuantity == 25
    assert parent.order.transmit is False
    assert target.order.orderType == "LMT" and target.order.action == "SELL" and target.order.lmtPrice == 54.0
    assert stop.order.orderType == "STP" and stop.order.action == "SELL" and stop.order.auxPrice == 48.0
    assert target.order.parentId == stop.order.parentId == parent.order.orderId
    assert target.order.transmit is False and stop.order.transmit is True
    for t in fake_ib.placed:
        assert t.order.tif == "GTC" and t.order.outsideRth is False
        assert t.order.account == "DU1234567"
        assert parse_ref(t.order.orderRef)[0] == intent.id


def test_unknown_symbol_places_nothing(ib_container, fake_ib):
    intent = submitted(ib_container, symbol="NOPE")
    assert intent.status is IntentStatus.BROKER_REJECTED
    assert fake_ib.placed == []


def test_partial_bracket_is_cancelled(ib_container, fake_ib):
    fake_ib.fail_on_place_index = 1  # parent placed, target fails
    intent = submitted(ib_container)
    assert intent.status is IntentStatus.BROKER_REJECTED
    assert fake_ib.cancelled == [fake_ib.placed[0].order.orderId]


def test_fills_flow_into_journal_with_pnl(ib_container, fake_ib):
    intent = submitted(ib_container)
    fake_ib.fill(fake_ib.by_kind("ENTRY"), 50.0, commission=1.0)
    assert ib_container.journal.get_intent(intent.id).status is IntentStatus.FILLED
    fake_ib.fill(fake_ib.by_kind("TARGET"), 54.0, commission=1.0)
    closed = ib_container.journal.get_intent(intent.id)
    assert closed.status is IntentStatus.CLOSED
    assert closed.realized_pnl == Decimal("98.0")  # 4 * 25 - 2 commission
    fake_ib.set_status(fake_ib.by_kind("TARGET"), "Filled")  # duplicate status update is ignored
    fills = [r for r in ib_container.journal.audit() if r["type"] == "OrderFilled"]
    assert len(fills) == 2


def test_losing_trade_counts_towards_daily_loss(ib_container, fake_ib):
    ib_container.limits.max_daily_loss = Decimal("50")
    submitted(ib_container)
    fake_ib.fill(fake_ib.by_kind("ENTRY"), 50.0)
    fake_ib.fill(fake_ib.by_kind("STOP"), 47.0)  # slipped below the stop
    assert ib_container.broker.account().realized_pnl_today == Decimal("-77.00")
    assert ib_container.kill_switch.is_on


def test_broker_cancel_marks_intent_rejected(ib_container, fake_ib):
    intent = submitted(ib_container)
    fake_ib.set_status(fake_ib.by_kind("ENTRY"), "Inactive", "Order rejected: no trading permission")
    after = ib_container.journal.get_intent(intent.id)
    assert after.status is IntentStatus.BROKER_REJECTED
    assert "no trading permission" in after.status_reason


def test_owner_cancel(ib_container, fake_ib):
    intent = submitted(ib_container)
    cancelled = ib_container.execution.cancel(intent.id)
    assert cancelled.status is IntentStatus.CANCELLED
    assert fake_ib.by_kind("ENTRY").order.orderId in fake_ib.cancelled


def test_cannot_cancel_after_entry_fill(ib_container, fake_ib):
    intent = submitted(ib_container)
    fake_ib.fill(fake_ib.by_kind("ENTRY"), 50.0)
    with pytest.raises(BrokerError):
        ib_container.broker.cancel_bracket(intent.id)


def test_orders_and_positions_mapping(ib_container, fake_ib):
    intent = submitted(ib_container)
    orders = {o.kind: o for o in ib_container.broker.orders(intent.id)}
    assert orders[OrderKind.ENTRY].limit_price == Decimal("50.0")
    assert orders[OrderKind.STOP].stop_price == Decimal("48.0")
    assert orders[OrderKind.STOP].parent_id == orders[OrderKind.ENTRY].id
    from ib_async import Position as IbPosition
    fake_ib.position_list = [IbPosition("DU1234567", Stock("AAPL", "SMART", "USD"), 25.0, 50.0, "")]
    [pos] = ib_container.broker.positions()
    assert pos.symbol == "AAPL" and pos.quantity == 25


def test_reconcile_flags_unknown_orders(ib_container, fake_ib):
    foreign = Trade(contract=Stock("TSLA", "SMART", "USD"),
                    order=Order(orderId=999, action="BUY", totalQuantity=1, orderType="LMT", lmtPrice=1.0),
                    orderStatus=OrderStatus(orderId=999, status="Submitted"))
    fake_ib.extra_open_trades = [foreign]
    assert ib_container.broker.reconcile() == 1
    warning = next(r for r in ib_container.journal.audit() if r["type"] == "ReconciliationWarning")
    assert warning["payload"]["symbol"] == "TSLA"
    assert fake_ib.cancelled == []  # never auto-cancelled


def test_api_returns_503_when_broker_down(ib_container, fake_ib):
    fake_ib.connected = False
    fake_ib.fail_connect = True
    client = TestClient(create_app(ib_container), headers={"X-API-Token": TOKEN})
    r = client.post("/plans", json={"symbol": "MSFT", "entry": "400", "stop": "392", "target": "416"})
    assert r.status_code == 503
    assert "Broker unavailable" in r.json()["detail"]


def test_api_updates_bars_from_ibkr_history(ib_container, fake_ib):
    from datetime import date

    from ib_async import BarData

    fake_ib.history[("AAPL", "1 day")] = [
        BarData(date=date(2026, 12, d), open=230.0, high=232.0, low=229.0, close=231.0 + d,
                volume=1_000_000) for d in (1, 2)
    ]
    fake_ib.history[("AAPL", "1 day")].insert(0, BarData(
        date=date(2026, 11, 30), open=228.0, high=230.0, low=227.0, close=229.0, volume=1_000_000))
    client = TestClient(create_app(ib_container), headers={"X-API-Token": TOKEN})
    # Clock: Wed 2 Dec 2026 13:00 New York, so 2 Dec is still trading and must not be saved
    r = client.post("/bars/AAPL/update", json={"start": "2026-11-30"})
    assert r.status_code == 200 and r.json()["ok"] is True and r.json()["written"] == 2
    bars = client.get("/bars/AAPL").json()["bars"]
    assert [b["ts"][:10] for b in bars] == ["2026-11-30", "2026-12-01"]
    assert {b["source"] for b in bars} == {"ibkr"}


# ---- Threaded session -----------------------------------------------------------
def test_threaded_session_runs_sync_and_async_calls():
    fake = FakeIB()
    session = IbkrSession(ib=fake)
    try:
        session.run(lambda: fake.connectAsync("127.0.0.1", 4002, clientId=1, timeout=1, readonly=False))
        assert session.run(fake.isConnected) is True
        assert session.run(fake.managedAccounts) == ["DU1234567"]
    finally:
        session.close()
    assert fake.connected is False


def test_container_refuses_live_port(tmp_path, limits, clock):
    from tradedesk.api.container import build_container

    s = Settings(TRADEDESK_API_TOKEN=TOKEN, TRADEDESK_DATA_DIR=tmp_path, _env_file=None,
                 broker=BrokerKind.IBKR, ibkr_port=4001)
    with pytest.raises(IbkrGuardError):
        build_container(settings=s, limits=limits, clock=clock)


def test_fill_timestamps_are_utc(ib_container, fake_ib):
    submitted(ib_container)
    fake_ib.fill(fake_ib.by_kind("ENTRY"), 50.0)
    row = next(r for r in ib_container.journal.audit() if r["type"] == "OrderFilled")
    assert datetime.fromisoformat(row["payload"]["ts"]).tzinfo == UTC


def test_readonly_mode_connects_readonly_and_refuses_orders(tmp_path, clock):
    s = Settings(TRADEDESK_API_TOKEN=TOKEN, TRADEDESK_DATA_DIR=tmp_path, _env_file=None,
                 broker=BrokerKind.IBKR, ibkr_port=4002, ibkr_readonly=True)
    fake = FakeIB()
    broker = IbkrBroker(InlineSession(fake), s, EventBus(), clock)
    broker.connect()
    assert fake.connect_calls[0]["readonly"] is True
    assert broker.account().equity == Decimal("10000.00")  # data still works
    from tradedesk.domain.models import OrderIntent, RiskDecision
    intent = OrderIntent(plan=plan(), quantity=1, status=IntentStatus.APPROVED, confirm_code="X",
                         risk=RiskDecision(passed=True, quantity=1, risk_amount=Decimal(2),
                                           position_value=Decimal(50), checks=[]),
                         expires_at=clock.now())
    with pytest.raises(BrokerError, match="read-only"):
        broker.submit_bracket(intent)
    with pytest.raises(BrokerError, match="read-only"):
        broker.cancel_bracket(intent.id)
    assert fake.placed == []


def test_fx_rate_fetched_when_account_has_no_usd(ib_container, fake_ib):
    fake_ib.values = [v for v in fake_ib.values if v.tag != "ExchangeRate" and v.currency != "USD"]
    acct = ib_container.broker.account()
    assert acct.equity == Decimal("10000.00")  # 9200 EUR at ~1.087 USD per EUR
    assert acct.cash == Decimal("0")  # no USD ledger yet
    ib_container.broker.account()
    assert fake_ib.fx_requests == ["EURUSD"]  # cached, fetched once


def test_fx_rate_unavailable_is_broker_error(ib_container, fake_ib):
    fake_ib.values = [v for v in fake_ib.values if v.tag != "ExchangeRate"]
    fake_ib.fx_closes = {}
    with pytest.raises(BrokerError, match="No USD exchange rate"):
        ib_container.broker.account()


def test_ecb_fallback_used_before_ibkr_fx(ib_settings, clock):
    fake = FakeIB()
    fake.values = [v for v in fake.values if v.tag != "ExchangeRate" and v.currency != "USD"]
    broker = IbkrBroker(InlineSession(fake), ib_settings, EventBus(), clock,
                        fx_fallback=lambda base: Decimal("0.92"))
    broker.connect()
    assert broker.account().equity == Decimal("10000.00")
    assert fake.fx_requests == []  # IBKR FX data not needed


def test_ibkr_fx_used_when_ecb_unavailable(ib_settings, clock):
    fake = FakeIB()
    fake.values = [v for v in fake.values if v.tag != "ExchangeRate"]
    broker = IbkrBroker(InlineSession(fake), ib_settings, EventBus(), clock, fx_fallback=lambda base: None)
    broker.connect()
    assert broker.account().equity == Decimal("10000.00")
    assert fake.fx_requests == ["EURUSD"]
