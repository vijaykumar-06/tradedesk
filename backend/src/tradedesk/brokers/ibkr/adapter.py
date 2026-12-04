"""Interactive Brokers broker adapter (paper only). Spec: docs/specs/ibkr-adapter.md.

Implements `tradedesk.execution.broker.Broker`. Every order carries
`orderRef = "td:<intent_id>:<KIND>"` so fills can be matched back to the journal.
"""

from __future__ import annotations

import logging
import math
import time
from collections import defaultdict
from collections.abc import Callable
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

from tradedesk.config import Settings
from tradedesk.core.clock import Clock
from tradedesk.core.events import EventBus
from tradedesk.domain.models import (
    AccountSnapshot,
    Order,
    OrderIntent,
    OrderKind,
    OrderStatus,
    Position,
    Side,
)
from tradedesk.execution.broker import BrokerError

from .guards import IbkrGuardError, check_accounts, check_port, mask_account
from .session import Session

log = logging.getLogger(__name__)

REF_PREFIX = "td"
DONE_CANCELLED = {"Cancelled", "ApiCancelled"}
REJECTED = {"Inactive"}
RECONNECT_MAX_SECONDS = 300
FX_CACHE_SECONDS = 3600


def order_ref(intent_id: str, kind: OrderKind) -> str:
    return f"{REF_PREFIX}:{intent_id}:{kind.value}"


def parse_ref(ref: str | None) -> tuple[str, OrderKind] | None:
    parts = (ref or "").split(":")
    if len(parts) != 3 or parts[0] != REF_PREFIX:
        return None
    try:
        return parts[1], OrderKind(parts[2])
    except ValueError:
        return None


def to_decimal(value: Any) -> Decimal | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(number) or math.isinf(number) or abs(number) > 1e300:  # IB uses 1.7e308 for "unset"
        return None
    try:
        return Decimal(str(value))
    except InvalidOperation:
        return None


def _commission(report: Any) -> Decimal:
    """ib_async >= 2 names it commissionAndFees; older versions used commission."""
    value = getattr(report, "commissionAndFees", None)
    if value is None:
        value = getattr(report, "commission", None)
    return to_decimal(value) or Decimal(0)


def map_status(ib_status: str) -> OrderStatus:
    if ib_status == "Filled":
        return OrderStatus.FILLED
    if ib_status in DONE_CANCELLED:
        return OrderStatus.CANCELLED
    if ib_status in REJECTED:
        return OrderStatus.REJECTED
    return OrderStatus.WORKING


class IbkrBroker:
    name = "ibkr-paper"

    def __init__(self, session: Session, settings: Settings, bus: EventBus, clock: Clock,
                 known_intent: Callable[[str], bool] = lambda _id: True,
                 fx_fallback: Callable[[str], Decimal | None] | None = None) -> None:
        self._session = session
        self._ib = session.ib
        self._settings = settings
        self._bus = bus
        self._clock = clock
        self._known_intent = known_intent
        self._fx_fallback = fx_fallback
        self._account = ""
        self._guard_error: str | None = None
        self._published: set[int] = set()
        self._entry_cost: dict[str, Decimal] = {}
        self._local_realized: dict[date, Decimal] = defaultdict(Decimal)
        self._next_retry = 0.0
        self._backoff = 5.0
        self._fx_cache: dict[str, tuple[Decimal, float]] = {}

        self._ib.orderStatusEvent += self._on_order_status
        self._ib.errorEvent += self._on_error
        self._ib.disconnectedEvent += self._on_disconnected

    # ---- Connection -------------------------------------------------------
    def connect(self) -> None:
        s = self._settings
        check_port(s.ibkr_port, s.trading_mode)
        try:
            self._session.run(lambda: self._ib.connectAsync(
                s.ibkr_host, s.ibkr_port, clientId=s.ibkr_client_id,
                timeout=s.ibkr_connect_timeout, readonly=s.ibkr_readonly),
                timeout=s.ibkr_connect_timeout + 5)
        except BrokerError:
            raise
        except Exception as exc:  # surface any connection failure as a broker error
            raise BrokerError(f"Cannot connect to IB Gateway on port {s.ibkr_port}: {exc}") from exc

        try:
            account = check_accounts(self._session.run(self._ib.managedAccounts), s.ibkr_account)
        except IbkrGuardError as exc:
            self._guard_error = str(exc)
            self._session.run(self._ib.disconnect)
            self._bus.publish("BrokerGuardFailed", broker=self.name, reason=str(exc))
            raise

        self._account = account
        self._guard_error = None
        self._backoff = 5.0
        self._session.run(lambda: self._ib.reqPnL(account))
        self._bus.publish("BrokerConnected", broker=self.name, account=mask_account(account),
                          readonly=s.ibkr_readonly)
        self.reconcile()

    def _require_write(self) -> None:
        if self._settings.ibkr_readonly:
            raise BrokerError("IBKR connection is read-only (IBKR_READONLY=true); orders are disabled")

    def is_connected(self) -> bool:
        return bool(self._account) and self._guard_error is None and self._ib.isConnected()

    def _require_connection(self) -> None:
        if self._guard_error:
            raise IbkrGuardError(self._guard_error)
        if self.is_connected():
            return
        now = time.monotonic()
        if now < self._next_retry:
            raise BrokerError("IBKR not connected (IB Gateway closed or logged out?)")
        try:
            self.connect()
        except IbkrGuardError:
            raise
        except BrokerError:
            self._next_retry = now + self._backoff
            self._backoff = min(self._backoff * 2, RECONNECT_MAX_SECONDS)
            raise

    # ---- Broker interface -------------------------------------------------
    def account(self) -> AccountSnapshot:
        self._require_connection()
        values = self._session.run(lambda: self._ib.accountValues(self._account))

        def find(tag: str, currency: str | None = None) -> tuple[Decimal | None, str]:
            for v in values:
                if v.tag == tag and (currency is None or v.currency == currency):
                    return to_decimal(v.value), v.currency
            return None, ""

        net_liq, base = find("NetLiquidation")
        if net_liq is None:
            raise BrokerError("Account values not received yet; try again in a few seconds")
        if base in ("USD", "BASE"):
            usd_rate = Decimal(1)
        else:
            usd_rate, _ = find("ExchangeRate", "USD")  # base currency per 1 USD
            if not usd_rate:  # IBKR only reports rates for currencies the account holds
                usd_rate = self._base_per_usd(base)
        cash_usd, _ = find("CashBalance", "USD")  # cash account: only the USD ledger buys US stocks

        ib_realized: Decimal | None = None
        for pnl in self._session.run(lambda: self._ib.pnl(self._account)):
            value = to_decimal(pnl.realizedPnL)
            if value is not None:
                ib_realized = value / usd_rate
        local = self._local_realized[self._clock.trading_day()]
        realized = local if ib_realized is None else min(local, ib_realized)  # take the worse figure

        q = Decimal("0.01")
        return AccountSnapshot(equity=(net_liq / usd_rate).quantize(q), cash=(cash_usd or Decimal(0)),
                               realized_pnl_today=realized.quantize(q), currency="USD")

    def _base_per_usd(self, base: str) -> Decimal:
        """Base-currency units per 1 USD, cached for an hour.

        Order: the injected fallback (ECB reference rates), then IBKR FX midpoint
        data, which only works with an FX market-data permission.
        """
        from ib_async import Forex

        cached = self._fx_cache.get(base)
        if cached and time.monotonic() - cached[1] < FX_CACHE_SECONDS:
            return cached[0]
        if self._fx_fallback is not None:
            rate = self._fx_fallback(base)
            if rate:
                self._fx_cache[base] = (rate, time.monotonic())
                return rate
        for pair, invert in ((f"{base}USD", True), (f"USD{base}", False)):
            try:
                bars = self._session.run(lambda pair=pair: self._ib.reqHistoricalDataAsync(
                    Forex(pair), "", "3 D", "1 day", "MIDPOINT", False, timeout=10), timeout=15)
            except Exception:  # unknown pair or no data; try the other direction
                continue
            close = to_decimal(bars[-1].close) if bars else None
            if close:
                rate = (Decimal(1) / close) if invert else close
                self._fx_cache[base] = (rate, time.monotonic())
                return rate
        raise BrokerError(f"No USD exchange rate available for base currency {base}")

    def positions(self) -> list[Position]:
        self._require_connection()
        result = []
        for p in self._session.run(lambda: self._ib.positions(self._account)):
            qty = int(p.position)
            if qty:
                result.append(Position(symbol=p.contract.symbol, quantity=qty,
                                       avg_price=to_decimal(p.avgCost) or Decimal(0)))
        return result

    def orders(self, intent_id: str | None = None) -> list[Order]:
        self._require_connection()
        result = []
        for trade in self._session.run(self._ib.trades):
            parsed = parse_ref(trade.order.orderRef)
            if parsed is None or (intent_id and parsed[0] != intent_id):
                continue
            result.append(self._to_domain(trade, *parsed))
        return result

    def submit_bracket(self, intent: OrderIntent) -> list[Order]:
        from ib_async import LimitOrder, Stock, StopOrder

        self._require_write()
        self._require_connection()
        plan = intent.plan
        if plan.side is not Side.BUY:
            raise BrokerError("Only long brackets are supported")

        contract = Stock(plan.symbol, "SMART", "USD")
        qualified = self._session.run(lambda: self._ib.qualifyContractsAsync(contract))
        if not qualified or qualified[0] is None:
            raise BrokerError(f"IBKR does not recognise the US stock symbol {plan.symbol}")
        contract = qualified[0]

        common = {"tif": "GTC", "outsideRth": False, "account": self._account}
        qty = intent.quantity

        def build() -> list[Any]:
            parent_id = self._ib.client.getReqId()
            parent = LimitOrder("BUY", qty, float(plan.entry), orderId=parent_id, transmit=False,
                                orderRef=order_ref(intent.id, OrderKind.ENTRY), **common)
            target = LimitOrder("SELL", qty, float(plan.target), orderId=self._ib.client.getReqId(),
                                parentId=parent_id, transmit=False,
                                orderRef=order_ref(intent.id, OrderKind.TARGET), **common)
            stop = StopOrder("SELL", qty, float(plan.stop), orderId=self._ib.client.getReqId(),
                             parentId=parent_id, transmit=True,  # last child sends the whole bracket
                             orderRef=order_ref(intent.id, OrderKind.STOP), **common)
            return [parent, target, stop]

        def place(orders: list[Any]) -> list[Any]:
            placed = []
            try:
                for o in orders:
                    placed.append(self._ib.placeOrder(contract, o))
            except Exception as exc:
                if placed:
                    self._ib.cancelOrder(placed[0].order)  # cancelling the parent drops the children
                raise BrokerError(f"IBKR rejected the bracket: {exc}") from exc
            return placed

        trades = self._session.run(lambda: place(build()))
        return [self._to_domain(t, intent.id, kind)
                for t, kind in zip(trades, (OrderKind.ENTRY, OrderKind.TARGET, OrderKind.STOP), strict=True)]

    def cancel_bracket(self, intent_id: str) -> None:
        self._require_write()
        self._require_connection()
        trades = [t for t in self._session.run(self._ib.trades)
                  if (p := parse_ref(t.order.orderRef)) and p[0] == intent_id]
        if not trades:
            raise BrokerError("No IBKR orders found for this intent")
        for t in trades:
            parsed = parse_ref(t.order.orderRef)
            if parsed and parsed[1] is OrderKind.ENTRY and t.orderStatus.status == "Filled":
                raise BrokerError("Entry already filled; close the position instead")
        for t in trades:
            if map_status(t.orderStatus.status) is OrderStatus.WORKING:
                self._session.run(lambda t=t: self._ib.cancelOrder(t.order))

    # ---- Reconciliation ---------------------------------------------------
    def reconcile(self) -> int:
        """Warn about open IBKR orders that TradeDesk did not create. Never cancels them."""
        warnings = 0
        for trade in self._session.run(self._ib.openTrades):
            parsed = parse_ref(trade.order.orderRef)
            if parsed is None or not self._known_intent(parsed[0]):
                warnings += 1
                self._bus.publish("ReconciliationWarning", broker=self.name,
                                  symbol=trade.contract.symbol, ib_order_id=trade.order.orderId,
                                  detail="Open IBKR order not created by TradeDesk; left untouched")
        return warnings

    # ---- IB event handlers (run on the IB loop thread) --------------------
    def _on_order_status(self, trade: Any) -> None:
        parsed = parse_ref(trade.order.orderRef)
        if parsed is None:
            return
        intent_id, kind = parsed
        status = trade.orderStatus.status
        order_id = trade.order.orderId

        if status == "Filled" and order_id not in self._published:
            self._published.add(order_id)
            self._publish_fill(trade, intent_id, kind)
        elif kind is OrderKind.ENTRY and (status in DONE_CANCELLED or status in REJECTED):
            reason = next((e.message for e in reversed(trade.log) if e.message), status)
            self._bus.publish("BrokerOrderCancelled", broker=self.name, intent_id=intent_id,
                              status=status, reason=reason)

    def _publish_fill(self, trade: Any, intent_id: str, kind: OrderKind) -> None:
        qty = int(trade.orderStatus.filled or trade.order.totalQuantity)
        price = to_decimal(trade.orderStatus.avgFillPrice) or Decimal(0)
        commission = sum((_commission(f.commissionReport) for f in trade.fills if f.commissionReport),
                         Decimal(0))
        value = price * qty
        realized: Decimal | None = None
        if kind is OrderKind.ENTRY:
            self._entry_cost[intent_id] = value + commission
        else:
            cost = self._entry_cost.pop(intent_id, None)
            if cost is not None:
                realized = value - commission - cost
                self._local_realized[self._clock.trading_day()] += realized
        self._bus.publish(
            "OrderFilled", order_id=f"ib-{trade.order.orderId}", intent_id=intent_id,
            symbol=trade.contract.symbol,
            side=(Side.BUY if trade.order.action == "BUY" else Side.SELL).value, kind=kind.value,
            quantity=qty, price=str(price), ts=self._clock.now().isoformat(), commission=str(commission),
            realized_pnl=str(realized) if realized is not None else None)

    def _on_error(self, req_id: int, code: int, message: str, _contract: Any = None) -> None:
        # 2104/2106/2158 etc. are "data farm OK" notices; keep them out of the audit log.
        if code in {2104, 2106, 2107, 2108, 2158}:
            return
        self._bus.publish("BrokerError", broker=self.name, request_id=req_id, code=code, message=message)

    def _on_disconnected(self) -> None:
        self._bus.publish("BrokerDisconnected", broker=self.name)

    # ---- Mapping ----------------------------------------------------------
    def _to_domain(self, trade: Any, intent_id: str, kind: OrderKind) -> Order:
        o = trade.order
        return Order(
            id=f"ib-{o.orderId}", intent_id=intent_id, symbol=trade.contract.symbol,
            side=Side.BUY if o.action == "BUY" else Side.SELL, kind=kind, quantity=int(o.totalQuantity),
            limit_price=to_decimal(o.lmtPrice) if o.orderType == "LMT" else None,
            stop_price=to_decimal(o.auxPrice) if o.orderType == "STP" else None,
            status=map_status(trade.orderStatus.status),
            parent_id=f"ib-{o.parentId}" if o.parentId else None,
            broker_ref=str(o.permId) if o.permId else None,
        )
