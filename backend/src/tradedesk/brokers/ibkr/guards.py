"""Safety guards for the IBKR connection. See docs/SAFETY.md and docs/specs/ibkr-adapter.md."""

from __future__ import annotations

from tradedesk.config import TradingMode
from tradedesk.execution.broker import BrokerError

PAPER_PORTS = frozenset({4002, 7497})  # IB Gateway paper, TWS paper
LIVE_PORTS = frozenset({4001, 7496})  # IB Gateway live, TWS live
PAPER_ACCOUNT_PREFIX = "DU"


class IbkrGuardError(BrokerError):
    """A safety guard refused the connection. Never retried automatically."""


def check_port(port: int, mode: TradingMode) -> None:
    if mode is not TradingMode.PAPER:
        raise IbkrGuardError("Live trading is not enabled in this version")
    if port in LIVE_PORTS:
        raise IbkrGuardError(f"Port {port} is a LIVE trading port. Use 4002 (Gateway) or 7497 (TWS).")
    if port not in PAPER_PORTS:
        raise IbkrGuardError(f"Port {port} is not a known paper port. Use 4002 (Gateway) or 7497 (TWS).")


def mask_account(account: str) -> str:
    """Show only the prefix and last 3 characters, for logs and events."""
    return f"{account[:2]}***{account[-3:]}" if len(account) > 5 else "***"


def check_accounts(accounts: list[str], wanted: str = "") -> str:
    """Return the paper account to trade. Refuse if any live account is logged in."""
    accounts = [a.strip() for a in accounts if a.strip()]
    if not accounts:
        raise IbkrGuardError("IB Gateway reported no accounts")
    live = [a for a in accounts if not a.startswith(PAPER_ACCOUNT_PREFIX)]
    if live:
        raise IbkrGuardError(
            "IB Gateway is logged in to a non-paper account "
            f"({', '.join(mask_account(a) for a in live)}). Log in with your paper username."
        )
    if wanted:
        if wanted not in accounts:
            raise IbkrGuardError(f"IBKR_ACCOUNT {mask_account(wanted)} is not in this session")
        return wanted
    if len(accounts) > 1:
        raise IbkrGuardError("Several paper accounts found; set IBKR_ACCOUNT in .env")
    return accounts[0]
