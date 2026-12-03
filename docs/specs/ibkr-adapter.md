# Spec: IBKR broker adapter (Phase 1)

**Owner directory:** `backend/src/tradedesk/brokers/ibkr/`
**Implements:** `tradedesk.execution.broker.Broker`
**Library:** `ib_async` (talks to IB Gateway or TWS)

## Requirements

1. `connect()` to IB Gateway on `IBKR_HOST`/`IBKR_PORT`/`IBKR_CLIENT_ID`.
   Paper ports are 4002 (Gateway) and 7497 (TWS). **Refuse to connect to the
   live ports 4001/7496 unless `TRADING_MODE=live` and
   `LIVE_TRADING_CONFIRMED=true`** — and in Phase 1 refuse live entirely.
2. After connecting, read the account ID and refuse to trade if it does not
   start with `DU` (IBKR paper accounts) while in paper mode.
3. `submit_bracket(intent)` places a parent LMT buy order with two children:
   a STP sell (stop) and a LMT sell (target), linked as OCO, `tif=GTC`,
   `outsideRth=False`. Every order carries `orderRef="td:<intent_id>:<KIND>"`
   (KIND = ENTRY, STOP or TARGET) so fills can be matched back to the journal.
   The parent and target are sent with `transmit=False` and the stop with
   `transmit=True`, so IBKR activates all three together. If any placement
   fails, the parent is cancelled (which removes the children).
4. `account()` returns an `AccountSnapshot` **in USD**, whatever the IBKR base
   currency (an Irish account is usually EUR):
   - equity = `NetLiquidation` (base) ÷ `ExchangeRate[USD]` (base per 1 USD)
   - cash = `CashBalance[USD]` only — a cash account can buy US stocks only
     with USD, so EUR cash must be converted in IBKR first
   - realised P&L today = the worse of IBKR's `reqPnL().realizedPnL`
     (converted) and TradeDesk's own figure from today's fills
5. `positions()` and `open_orders()` map IBKR objects to domain models.
6. Subscribe to `execDetailsEvent` and `orderStatusEvent`; publish
   `OrderFilled`/`OrderStatusChanged` events on the TradeDesk event bus.
7. Reconcile on startup: any IBKR order whose `orderRef` is unknown to the
   journal raises a `ReconciliationWarning` event and is shown on the dashboard.
   Never auto-cancel.
8. If the Gateway disconnects, publish `BrokerDisconnected`, retry with backoff,
   and make `submit_bracket` fail fast with a clear error while disconnected.

## Tests

- Unit tests with a fake `IB` object (no network) for order construction,
  port/account guards and status mapping.
- A manual test script `scripts/ibkr_smoke_test.py` that connects to the paper
  Gateway, prints the account summary and places and cancels one 1-share
  limit order far from the market — only when run by hand.

## Out of scope
Options, short selling, margin, algos, market-data subscriptions (see the market
data spec).

## Implementation notes (Phase 1)

- `session.py`: ib_async runs on its own event-loop thread (`IbkrSession`);
  API worker threads call it through `session.run(fn)`. Tests use
  `InlineSession` with `tests/fakes/fake_ib.py`.
- `guards.py`: port, mode and `DU` account checks. A guard failure is never
  retried automatically. Account numbers are masked (`DU***567`) in events.
- Reconnect: a failed call waits 5 s, doubling to 5 min, before trying again.
  While disconnected, API calls that need the broker return HTTP 503.
- `BrokerOrderCancelled` events (entry cancelled or rejected by IBKR) move a
  SUBMITTED intent to BROKER_REJECTED with IBKR's reason.
- IB "data farm OK" notices (2104, 2106, 2107, 2108, 2158) are not audited.
