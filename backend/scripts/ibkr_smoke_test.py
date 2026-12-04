"""Manual check of the IBKR paper connection. Run by hand only, with IB Gateway open.

    python scripts/ibkr_smoke_test.py               # read-only: connect, account, positions, orders
    python scripts/ibkr_smoke_test.py --test-order  # also place and cancel one far-away paper order

The test order goes through the normal TradeDesk flow (risk check, confirm code,
approval) for a buy limit far below the market, so it will not fill. It is then
cancelled. It needs "Read-Only API" unticked in IB Gateway. Without --test-order the script
connects in read-only mode, so it also works while "Read-Only API" is ticked.
"""

from __future__ import annotations

import argparse
import logging
import sys
import time
from decimal import Decimal

from tradedesk.api.container import build_container
from tradedesk.brokers.ibkr.guards import mask_account
from tradedesk.config import BrokerKind, Settings
from tradedesk.domain.models import IntentStatus, TradePlan
from tradedesk.execution.broker import BrokerError


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--test-order", action="store_true")
    parser.add_argument("--symbol", default="AAPL")
    parser.add_argument("--entry", default="1.00", help="Far below the market so it cannot fill")
    args = parser.parse_args()
    logging.basicConfig(level=logging.WARNING)

    settings = Settings()
    settings.broker = BrokerKind.IBKR
    settings.ibkr_client_id += 1  # don't clash with a running TradeDesk API
    settings.ibkr_readonly = not args.test_order  # data-only unless we test an order
    mode = "read-only" if settings.ibkr_readonly else "orders enabled"
    print(f"Connecting to IB Gateway at {settings.ibkr_host}:{settings.ibkr_port} (paper only, {mode})...")
    c = build_container(settings=settings)
    broker = c.broker
    if not broker.is_connected():  # type: ignore[attr-defined]
        print("Not connected. Is IB Gateway running, logged in with your PAPER user, API on port 4002?")
        for row in c.journal.audit(limit=5):
            if row["type"] in ("BrokerGuardFailed", "BrokerError"):
                print("  ", row["type"], row["payload"])
        return 1

    print("Connected to paper account", mask_account(broker._account))  # type: ignore[attr-defined]
    time.sleep(2)  # let account values arrive
    try:
        acct = broker.account()
        print(f"Equity ${acct.equity} | USD cash ${acct.cash} | realised today ${acct.realized_pnl_today}")
    except BrokerError as exc:
        print("Account values not ready:", exc)
    print("Positions:", [(p.symbol, p.quantity) for p in broker.positions()] or "none")
    print("TradeDesk orders at IBKR:", len(broker.orders()))

    if args.test_order:
        entry = Decimal(args.entry)
        plan = TradePlan(symbol=args.symbol, entry=entry, stop=entry * Decimal("0.9"),
                         target=entry * Decimal("1.2"), strategy="smoke-test",
                         rationale="Connectivity test far below the market; will be cancelled")
        intent = c.execution.propose(plan)
        print(f"\nTest plan: {intent.quantity} x {plan.symbol} @ {plan.entry} -> {intent.status.value}")
        print("  ", intent.status_reason)
        if intent.status is not IntentStatus.PENDING_APPROVAL:
            return 1
        code = input(f"Type the confirm code {intent.confirm_code} to send it to the PAPER account: ")
        intent = c.execution.approve(intent.id, code)
        print("Result:", intent.status.value, "|", intent.status_reason)
        if intent.status is IntentStatus.SUBMITTED:
            time.sleep(3)
            for o in broker.orders(intent.id):
                print(f"   {o.kind.value:6} {o.side.value:4} {o.quantity} status={o.status.value}")
            c.execution.cancel(intent.id)
            time.sleep(2)
            print("Cancelled. Final:", [(o.kind.value, o.status.value) for o in broker.orders(intent.id)])

    broker._session.close()  # type: ignore[attr-defined]
    return 0


if __name__ == "__main__":
    sys.exit(main())
