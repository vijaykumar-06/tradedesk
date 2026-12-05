"""Application settings, loaded from environment variables and `.env`."""

from __future__ import annotations

from decimal import Decimal
from enum import Enum
from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class TradingMode(str, Enum):
    PAPER = "paper"
    LIVE = "live"


class BrokerKind(str, Enum):
    SIM = "sim"  # built-in simulated broker (no IBKR needed)
    IBKR = "ibkr"  # Interactive Brokers through IB Gateway (paper port only)


class RiskLimits(BaseSettings):
    """Hard risk limits. See docs/SAFETY.md."""

    model_config = SettingsConfigDict(env_prefix="RISK_", env_file=".env", extra="ignore")

    max_loss_per_trade: Decimal = Decimal("50")
    max_daily_loss: Decimal = Decimal("150")
    max_open_positions: int = 3
    max_position_pct: Decimal = Decimal("20")
    min_reward_risk: Decimal = Decimal("1.5")
    max_trades_per_day: int = 3
    earnings_blackout_days: int = 3
    allowed_symbols: list[str] = Field(default_factory=list)  # empty = any
    blocked_symbols: list[str] = Field(default_factory=list)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="", env_file=".env", extra="ignore")

    trading_mode: TradingMode = TradingMode.PAPER
    broker: BrokerKind = BrokerKind.SIM
    live_trading_confirmed: bool = False
    account_currency: str = "USD"

    api_token: str = Field(default="change-me", alias="TRADEDESK_API_TOKEN")
    data_dir: Path = Field(default=Path("data"), alias="TRADEDESK_DATA_DIR")
    approval_ttl_minutes: int = 120

    paper_starting_cash: Decimal = Decimal("10000")

    ibkr_host: str = "127.0.0.1"
    ibkr_port: int = 4002
    ibkr_client_id: int = 17
    ibkr_account: str = ""  # optional; needed only if the login has several paper accounts
    ibkr_connect_timeout: float = 10
    ibkr_readonly: bool = False  # True = data only; TradeDesk then refuses to send orders

    # Free research history (adjusted daily bars) from tiingo.com. Optional.
    tiingo_api_key: SecretStr = SecretStr("")
    # Upcoming earnings dates from finnhub.io (free). Without it the earnings
    # blackout check reports "unknown - check manually".
    finnhub_api_key: SecretStr = SecretStr("")
    # SEC EDGAR asks automated clients to identify themselves: "TradeDesk Your Name you@example.com"
    sec_user_agent: str = ""
    # Optional free key from openfigi.com: faster CUSIP -> ticker lookups for 13F data
    openfigi_api_key: SecretStr = SecretStr("")

    @property
    def database_url(self) -> str:
        return f"sqlite:///{(self.data_dir / 'tradedesk.db').as_posix()}"

    @property
    def kill_switch_file(self) -> Path:
        return self.data_dir / "STOP_TRADING"


class LiveTradingNotAllowed(RuntimeError):
    pass


def assert_mode_allowed(settings: Settings) -> None:
    """Live trading is disabled until Phase 5 (docs/SAFETY.md)."""
    if settings.trading_mode is TradingMode.LIVE:
        raise LiveTradingNotAllowed(
            "Live trading is not enabled in this version. Use TRADING_MODE=paper."
        )
