"""Shared domain models. Imported by every module; imports nothing from TradeDesk."""

from __future__ import annotations

import hashlib
import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from enum import Enum

from pydantic import BaseModel, ConfigDict, Field, model_validator


def utcnow() -> datetime:
    return datetime.now(UTC)


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


class Side(str, Enum):
    BUY = "BUY"
    SELL = "SELL"


class IntentStatus(str, Enum):
    PENDING_APPROVAL = "PENDING_APPROVAL"
    APPROVED = "APPROVED"
    SUBMITTED = "SUBMITTED"
    FILLED = "FILLED"  # entry filled, position open
    CLOSED = "CLOSED"  # stop or target filled
    REJECTED = "REJECTED"  # rejected by the owner
    BLOCKED = "BLOCKED"  # failed a risk check
    EXPIRED = "EXPIRED"
    CANCELLED = "CANCELLED"
    BROKER_REJECTED = "BROKER_REJECTED"

    @property
    def is_open(self) -> bool:
        """Counts towards open-position limits."""
        return self in {
            IntentStatus.PENDING_APPROVAL,
            IntentStatus.APPROVED,
            IntentStatus.SUBMITTED,
            IntentStatus.FILLED,
        }


class OrderKind(str, Enum):
    ENTRY = "ENTRY"
    STOP = "STOP"
    TARGET = "TARGET"


class OrderStatus(str, Enum):
    WORKING = "WORKING"
    INACTIVE = "INACTIVE"  # child order waiting for its parent to fill
    FILLED = "FILLED"
    CANCELLED = "CANCELLED"
    REJECTED = "REJECTED"


class Bar(BaseModel):
    model_config = ConfigDict(frozen=True)

    symbol: str
    ts: datetime  # when the bar CLOSED (UTC); daily bars use 16:00 New York
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: int = 0
    interval: str = "1d"
    # "ibkr" = raw broker prices; "research" = split/dividend-adjusted, never used for orders
    source: str = "unknown"


class TradePlan(BaseModel):
    """A proposed long trade. Produced by a strategy, the scanner or by hand."""

    model_config = ConfigDict(frozen=True)

    id: str = Field(default_factory=lambda: new_id("plan"))
    symbol: str
    side: Side = Side.BUY
    entry: Decimal = Field(gt=0, description="Limit price for the entry order")
    stop: Decimal = Field(gt=0)
    target: Decimal = Field(gt=0)
    strategy: str = "manual"
    rationale: str = ""
    next_earnings: date | None = None
    created_at: datetime = Field(default_factory=utcnow)

    @model_validator(mode="after")
    def _check_prices(self) -> TradePlan:
        object.__setattr__(self, "symbol", self.symbol.strip().upper())
        if self.side is Side.BUY and not (self.stop < self.entry < self.target):
            raise ValueError("For a long trade the prices must be stop < entry < target")
        return self

    @property
    def risk_per_share(self) -> Decimal:
        return abs(self.entry - self.stop)

    @property
    def reward_per_share(self) -> Decimal:
        return abs(self.target - self.entry)

    @property
    def reward_risk(self) -> Decimal:
        return self.reward_per_share / self.risk_per_share


class RiskCheck(BaseModel):
    name: str
    passed: bool
    detail: str


class RiskDecision(BaseModel):
    passed: bool
    quantity: int
    risk_amount: Decimal
    position_value: Decimal
    checks: list[RiskCheck]
    decided_at: datetime = Field(default_factory=utcnow)

    @property
    def failures(self) -> list[RiskCheck]:
        return [c for c in self.checks if not c.passed]

    def summary(self) -> str:
        if self.passed:
            return f"PASS: {self.quantity} shares, {self.risk_amount} at risk"
        return "BLOCK: " + "; ".join(f"{c.name}: {c.detail}" for c in self.failures)


def confirm_code(symbol: str, side: Side, quantity: int, entry: Decimal, stop: Decimal,
                 target: Decimal) -> str:
    """Short code tied to the exact order. Any change gives a different code."""
    raw = f"{symbol}|{side.value}|{quantity}|{entry.normalize()}|{stop.normalize()}|{target.normalize()}"
    return hashlib.sha256(raw.encode()).hexdigest()[:6].upper()


class OrderIntent(BaseModel):
    """A sized, risk-checked order waiting for (or past) the owner's approval."""

    id: str = Field(default_factory=lambda: new_id("int"))
    plan: TradePlan
    quantity: int
    status: IntentStatus
    status_reason: str = ""
    risk: RiskDecision
    confirm_code: str
    created_at: datetime = Field(default_factory=utcnow)
    expires_at: datetime
    approved_at: datetime | None = None
    submitted_at: datetime | None = None
    closed_at: datetime | None = None
    realized_pnl: Decimal | None = None

    @property
    def symbol(self) -> str:
        return self.plan.symbol


class Order(BaseModel):
    id: str = Field(default_factory=lambda: new_id("ord"))
    intent_id: str
    symbol: str
    side: Side
    kind: OrderKind
    quantity: int
    limit_price: Decimal | None = None
    stop_price: Decimal | None = None
    status: OrderStatus = OrderStatus.WORKING
    parent_id: str | None = None
    broker_ref: str | None = None
    created_at: datetime = Field(default_factory=utcnow)


class Fill(BaseModel):
    order_id: str
    intent_id: str
    symbol: str
    side: Side
    kind: OrderKind
    quantity: int
    price: Decimal
    ts: datetime = Field(default_factory=utcnow)


class Position(BaseModel):
    symbol: str
    quantity: int
    avg_price: Decimal


class AccountSnapshot(BaseModel):
    equity: Decimal
    cash: Decimal
    realized_pnl_today: Decimal
    currency: str = "USD"
