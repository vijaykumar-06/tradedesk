"""Broker interface. IBKR, Kite and the paper broker all implement this."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from tradedesk.domain.models import AccountSnapshot, Order, OrderIntent, Position


class BrokerError(RuntimeError):
    """The broker refused or could not process a request."""


@runtime_checkable
class Broker(Protocol):
    name: str

    def account(self) -> AccountSnapshot: ...

    def positions(self) -> list[Position]: ...

    def orders(self, intent_id: str | None = None) -> list[Order]: ...

    def submit_bracket(self, intent: OrderIntent) -> list[Order]:
        """Place entry (limit buy) + stop + target as one bracket. Returns the three orders.

        Implementations publish "OrderFilled" events on the event bus with
        payload: intent_id, order_id, kind, side, symbol, quantity, price.
        """
        ...

    def cancel_bracket(self, intent_id: str) -> None:
        """Cancel the bracket if the entry has not filled yet."""
        ...
