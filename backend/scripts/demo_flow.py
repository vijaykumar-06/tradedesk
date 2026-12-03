"""Walk through one paper trade against a running TradeDesk API.

Usage (with the API running and TRADEDESK_API_TOKEN set in your shell):
    python scripts/demo_flow.py

The prices are made-up demo numbers for the paper broker, not a trade idea.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request

BASE = os.environ.get("TRADEDESK_URL", "http://127.0.0.1:8800")
TOKEN = os.environ.get("TRADEDESK_API_TOKEN", "")


def call(method: str, path: str, body: dict | None = None) -> dict | list:
    req = urllib.request.Request(
        BASE + path,
        method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"X-API-Token": TOKEN, "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        print(f"{method} {path} -> {exc.code}: {exc.read().decode()}")
        sys.exit(1)


def main() -> None:
    if not TOKEN:
        sys.exit("Set TRADEDESK_API_TOKEN in your shell first (same value as in .env).")

    print("1. Status:", json.dumps(call("GET", "/status")["account"]))

    plan = {"symbol": "DEMO", "entry": "100", "stop": "96", "target": "108",
            "strategy": "demo", "rationale": "Demo of the approval flow"}
    intent = call("POST", "/plans", plan)
    print(f"2. Plan -> {intent['status']}: {intent['status_reason']}")
    if intent["status"] != "PENDING_APPROVAL":
        sys.exit("Blocked by risk rules - see the reason above.")

    print(f"   {intent['quantity']} shares, confirm code {intent['confirm_code']}")
    typed = input("   Type the confirm code to approve (anything else rejects): ").strip()
    if typed.upper() != intent["confirm_code"]:
        call("POST", f"/intents/{intent['id']}/reject", {"reason": "demo declined"})
        sys.exit("   Rejected.")

    intent = call("POST", f"/intents/{intent['id']}/approve", {"confirm_code": typed})
    print("3. Approved ->", intent["status"], "|", intent["status_reason"])

    bars = [
        {"symbol": "DEMO", "ts": "2026-12-04T21:00:00Z", "open": "101", "high": "102",
         "low": "99.5", "close": "101.5"},
        {"symbol": "DEMO", "ts": "2026-12-07T21:00:00Z", "open": "103", "high": "108.5",
         "low": "102.5", "close": "108"},
    ]
    for bar in bars:
        fills = call("POST", "/paper/bars", bar)["fills"]
        for f in fills:
            print(f"4. Fill: {f['kind']} {f['side']} {f['quantity']} @ {f['price']}")

    final = call("GET", f"/intents/{intent['id']}")
    print(f"5. Result: {final['status']}, realised P&L {final['realized_pnl']}")
    print("6. Last audit events:")
    for row in call("GET", "/audit?limit=6"):
        print(f"   {row['ts'][:19]}  {row['type']}")


if __name__ == "__main__":
    main()
