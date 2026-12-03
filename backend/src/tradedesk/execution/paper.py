"""Simulated broker for paper trading and tests.

Fills bracket orders against bars you feed it with `on_bar`. Assumptions are
deliberately pessimistic:
- A limit entry fills at the limit, or at the open if the bar gaps below it.
- If a bar touches both stop and target, the stop is assumed to fill first.
- A stop that is gapped through fills at the open (worse than the stop).
- Commission: USD 0.005 per share, minimum USD 1 per order (IBKR-like).
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date
from decimal import Decimal

from tradedesk.core.clock import Clock
from tradedesk.core.events import EventBus
from tradedesk.domain.models import (
    AccountSnapshot,
    Bar,
    Fill,
    Order,
    OrderIntent,
    OrderKind,
    OrderStatus,
    Position,
    Side,
)
from tradedesk.execution.broker import BrokerError

COMMISSION_PER_SHARE = Decimal("0.005")
COMMISSION_MIN = Decimal("1")


def commission(quantity: int) -> Decimal:
    return max(COMMISSION_MIN, COMMISSION_PER_SHARE * quantity)


class PaperBroker:
    name = "paper"

    def __init__(self, starting_cash: Decimal, bus: EventBus, clock: Clock) -> None:
        self._cash = starting_cash
        self._bus = bus
        self._clock = clock
        self._orders: dict[str, Order] = {}
        self._positions: dict[str, Position] = {}
        self._entry_cost: dict[str, Decimal] = {}  # intent_id -> entry value incl. commission
        self._last_price: dict[str, Decimal] = {}
        self._realized: dict[date, Decimal] = defaultdict(Decimal)
        self.fills: list[Fill] = []

    # ---- Broker interface -------------------------------------------------
    def account(self) -> AccountSnapshot:
        market_value = sum(
            (p.quantity * self._last_price.get(p.symbol, p.avg_price) for p in self._positions.values()),
            Decimal(0),
        )
        return AccountSnapshot(
            equity=self._cash + market_value,
            cash=self._cash,
            realized_pnl_today=self._realized[self._clock.trading_day()],
        )

    def positions(self) -> list[Position]:
        return list(self._positions.values())

    def orders(self, intent_id: str | None = None) -> list[Order]:
        return [o for o in self._orders.values() if intent_id is None or o.intent_id == intent_id]

    def submit_bracket(self, intent: OrderIntent) -> list[Order]:
        plan = intent.plan
        if plan.side is not Side.BUY:
            raise BrokerError("Paper broker supports long brackets only")
        cost = plan.entry * intent.quantity + commission(intent.quantity)
        if cost > self._cash:
            raise BrokerError(f"Insufficient cash: need {cost}, have {self._cash}")
        entry = Order(intent_id=intent.id, symbol=plan.symbol, side=Side.BUY, kind=OrderKind.ENTRY,
                      quantity=intent.quantity, limit_price=plan.entry)
        stop = Order(intent_id=intent.id, symbol=plan.symbol, side=Side.SELL, kind=OrderKind.STOP,
                     quantity=intent.quantity, stop_price=plan.stop, parent_id=entry.id,
                     status=OrderStatus.INACTIVE)
        target = Order(intent_id=intent.id, symbol=plan.symbol, side=Side.SELL,
                       kind=OrderKind.TARGET, quantity=intent.quantity, limit_price=plan.target,
                       parent_id=entry.id, status=OrderStatus.INACTIVE)
        for o in (entry, stop, target):
            self._orders[o.id] = o
        return [entry, stop, target]

    def cancel_bracket(self, intent_id: str) -> None:
        orders = self.orders(intent_id)
        if any(o.kind is OrderKind.ENTRY and o.status is OrderStatus.FILLED for o in orders):
            raise BrokerError("Entry already filled; close the position instead")
        for o in orders:
            if o.status in (OrderStatus.WORKING, OrderStatus.INACTIVE):
                self._set_status(o, OrderStatus.CANCELLED)

    # ---- Simulation -------------------------------------------------------
    def on_bar(self, bar: Bar) -> list[Fill]:
        """Process one bar for its symbol and return the fills it caused."""
        self._last_price[bar.symbol] = bar.close
        new_fills: list[Fill] = []
        for entry in [o for o in self._orders.values()
                      if o.symbol == bar.symbol and o.kind is OrderKind.ENTRY
                      and o.status is OrderStatus.WORKING]:
            assert entry.limit_price is not None
            if bar.low <= entry.limit_price:
                price = min(bar.open, entry.limit_price)
                new_fills.append(self._fill(entry, price))
                for child in self.orders(entry.intent_id):
                    if child.parent_id == entry.id and child.status is OrderStatus.INACTIVE:
                        self._set_status(child, OrderStatus.WORKING)

        for intent_id in {o.intent_id for o in self._orders.values()
                          if o.symbol == bar.symbol and o.kind is not OrderKind.ENTRY
                          and o.status is OrderStatus.WORKING}:
            children = {o.kind: o for o in self.orders(intent_id) if o.kind is not OrderKind.ENTRY}
            stop, target = children[OrderKind.STOP], children[OrderKind.TARGET]
            assert stop.stop_price is not None and target.limit_price is not None
            if bar.low <= stop.stop_price:  # pessimistic: stop before target
                new_fills.append(self._fill(stop, min(bar.open, stop.stop_price)))
                self._set_status(target, OrderStatus.CANCELLED)
            elif bar.high >= target.limit_price:
                new_fills.append(self._fill(target, max(bar.open, target.limit_price)))
                self._set_status(stop, OrderStatus.CANCELLED)
        return new_fills

    # ---- Internals --------------------------------------------------------
    def _set_status(self, order: Order, status: OrderStatus) -> None:
        self._orders[order.id] = order.model_copy(update={"status": status})

    def _fill(self, order: Order, price: Decimal) -> Fill:
        self._set_status(order, OrderStatus.FILLED)
        fee = commission(order.quantity)
        value = price * order.quantity
        realized: Decimal | None = None
        if order.side is Side.BUY:
            self._cash -= value + fee
            self._entry_cost[order.intent_id] = value + fee
            pos = self._positions.get(order.symbol)
            if pos:
                total = pos.quantity + order.quantity
                avg = (pos.avg_price * pos.quantity + value) / total
                self._positions[order.symbol] = Position(symbol=order.symbol, quantity=total, avg_price=avg)
            else:
                self._positions[order.symbol] = Position(symbol=order.symbol,
                                                         quantity=order.quantity, avg_price=price)
        else:
            self._cash += value - fee
            realized = value - fee - self._entry_cost.pop(order.intent_id)
            self._realized[self._clock.trading_day()] += realized
            pos = self._positions[order.symbol]
            remaining = pos.quantity - order.quantity
            if remaining:
                self._positions[order.symbol] = pos.model_copy(update={"quantity": remaining})
            else:
                del self._positions[order.symbol]

        fill = Fill(order_id=order.id, intent_id=order.intent_id, symbol=order.symbol,
                    side=order.side, kind=order.kind, quantity=order.quantity, price=price,
                    ts=self._clock.now())
        self.fills.append(fill)
        self._bus.publish("OrderFilled", **fill.model_dump(mode="json"),
                          commission=str(fee),
                          realized_pnl=str(realized) if realized is not None else None)
        return fill
