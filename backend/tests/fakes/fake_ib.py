"""In-memory stand-in for ib_async.IB. No network. Uses real ib_async data classes."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

from ib_async import (
    AccountValue,
    CommissionReport,
    Execution,
    Fill,
    OrderStatus,
    PnL,
    Position,
    Stock,
    Trade,
    TradeLogEntry,
)

UNKNOWN_SYMBOLS = {"NOPE"}


class FakeEvent:
    def __init__(self) -> None:
        self.handlers: list[Any] = []

    def __iadd__(self, handler: Any) -> FakeEvent:
        self.handlers.append(handler)
        return self

    def emit(self, *args: Any) -> None:
        for h in self.handlers:
            h(*args)


class FakeClient:
    def __init__(self) -> None:
        self._next = 100

    def getReqId(self) -> int:
        self._next += 1
        return self._next


class FakeIB:
    def __init__(self, accounts: list[str] | None = None, base: str = "EUR") -> None:
        self.accounts = accounts if accounts is not None else ["DU1234567"]
        self.connected = False
        self.connect_calls: list[dict] = []
        self.fail_connect = False
        self.client = FakeClient()
        self.placed: list[Trade] = []
        self.cancelled: list[int] = []
        self.pnl_requests: list[str] = []
        self.fail_on_place_index: int | None = None
        self.orderStatusEvent = FakeEvent()
        self.errorEvent = FakeEvent()
        self.disconnectedEvent = FakeEvent()
        self.extra_open_trades: list[Trade] = []
        self.position_list: list[Position] = []
        self.realized_pnl = float("nan")
        self.fx_closes: dict[str, float] = {"EURUSD": 1.0869565}  # ~0.92 EUR per USD
        self.fx_requests: list[str] = []
        # Stock history: (symbol, barSize) -> list of BarData; requests are recorded
        self.history: dict[tuple[str, str], list[Any]] = {}
        self.history_requests: list[dict] = []
        self.values = [
            AccountValue("DU1234567", "NetLiquidation", "9200", base, ""),
            AccountValue("DU1234567", "ExchangeRate", "0.92", "USD", ""),
            AccountValue("DU1234567", "CashBalance", "5000", "USD", ""),
            AccountValue("DU1234567", "CashBalance", "4600", "EUR", ""),
        ]

    # connection
    async def connectAsync(self, host, port, clientId, timeout, readonly):
        self.connect_calls.append({"host": host, "port": port, "clientId": clientId, "readonly": readonly})
        if self.fail_connect:
            raise ConnectionRefusedError("Gateway not running")
        self.connected = True
        return self

    def isConnected(self) -> bool:
        return self.connected

    def disconnect(self) -> None:
        self.connected = False

    def managedAccounts(self) -> list[str]:
        return list(self.accounts)

    # data
    def reqPnL(self, account: str) -> PnL:
        self.pnl_requests.append(account)
        return PnL(account=account)

    def pnl(self, account: str = "") -> list[PnL]:
        return [PnL(account=account, realizedPnL=self.realized_pnl)]

    def accountValues(self, account: str = "") -> list[AccountValue]:
        return self.values

    def positions(self, account: str = "") -> list[Position]:
        return self.position_list

    async def reqHistoricalDataAsync(self, contract, endDateTime, durationStr, barSizeSetting,
                                     whatToShow, useRTH, formatDate=1, timeout=60):
        if contract.secType == "STK":
            self.history_requests.append({
                "symbol": contract.symbol, "end": endDateTime, "duration": durationStr,
                "bar_size": barSizeSetting, "what": whatToShow, "rth": useRTH, "format": formatDate})
            return list(self.history.get((contract.symbol, barSizeSetting), []))
        self.fx_requests.append(contract.symbol + contract.currency)
        close = self.fx_closes.get(contract.symbol + contract.currency)
        if close is None:
            return []
        return [SimpleNamespace(close=close)]

    async def qualifyContractsAsync(self, *contracts: Any) -> list[Any]:
        return [None if c.symbol in UNKNOWN_SYMBOLS else Stock(c.symbol, "SMART", "USD", conId=1)
                for c in contracts]

    # orders
    def placeOrder(self, contract: Any, order: Any) -> Trade:
        if self.fail_on_place_index is not None and len(self.placed) == self.fail_on_place_index:
            raise RuntimeError("simulated rejection")
        status = "PreSubmitted" if order.parentId else "Submitted"
        trade = Trade(contract=contract, order=order,
                      orderStatus=OrderStatus(orderId=order.orderId, status=status))
        self.placed.append(trade)
        return trade

    def cancelOrder(self, order: Any) -> None:
        self.cancelled.append(order.orderId)
        for t in self.placed:
            if t.order.orderId == order.orderId or t.order.parentId == order.orderId:
                self.set_status(t, "Cancelled")

    def trades(self) -> list[Trade]:
        return self.placed + self.extra_open_trades

    def openTrades(self) -> list[Trade]:
        return [t for t in self.trades() if t.orderStatus.status not in ("Filled", "Cancelled")]

    # test helpers
    def set_status(self, trade: Trade, status: str, message: str = "") -> None:
        trade.orderStatus.status = status
        if message:
            trade.log.append(TradeLogEntry(datetime.now(UTC), status, message))
        self.orderStatusEvent.emit(trade)

    def fill(self, trade: Trade, price: float, commission: float = 1.0) -> None:
        qty = trade.order.totalQuantity
        execution = Execution(execId=f"e{trade.order.orderId}", shares=qty, price=price,
                              side="BOT" if trade.order.action == "BUY" else "SLD",
                              orderId=trade.order.orderId, orderRef=trade.order.orderRef)
        trade.fills.append(Fill(trade.contract, execution,
                                CommissionReport(execId=execution.execId, commissionAndFees=commission),
                                datetime.now(UTC)))
        trade.orderStatus.filled = qty
        trade.orderStatus.remaining = 0
        trade.orderStatus.avgFillPrice = price
        self.set_status(trade, "Filled")
        for child in self.placed:  # children become active once the parent fills
            if child.order.parentId == trade.order.orderId and child.orderStatus.status == "PreSubmitted":
                child.orderStatus.status = "Submitted"

    def by_kind(self, kind: str) -> Trade:
        return next(t for t in self.placed if t.order.orderRef.endswith(f":{kind}"))
