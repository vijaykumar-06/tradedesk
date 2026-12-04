"""Deterministic risk engine: sizes a plan and returns PASS or BLOCK with reasons.

No AI, no network, no side effects. See docs/SAFETY.md.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_DOWN, Decimal

from tradedesk.config import RiskLimits
from tradedesk.domain.models import (
    AccountSnapshot,
    OrderIntent,
    RiskCheck,
    RiskDecision,
    Side,
    TradePlan,
)


@dataclass
class RiskContext:
    account: AccountSnapshot
    today: date
    open_intents: list[OrderIntent] = field(default_factory=list)
    approvals_today: int = 0
    kill_switch_on: bool = False
    kill_switch_reason: str = ""
    # From the earnings calendar (data/earnings.py). earnings_known_until set and
    # earnings_date None means "no earnings through that date"; both None = unknown.
    earnings_date: date | None = None
    earnings_known_until: date | None = None
    earnings_note: str = ""


class RiskEngine:
    def __init__(self, limits: RiskLimits) -> None:
        self.limits = limits

    def size(self, plan: TradePlan, account: AccountSnapshot) -> int:
        """Largest whole-share quantity that respects loss, position and cash caps."""
        by_risk = self.limits.max_loss_per_trade / plan.risk_per_share
        by_position = account.equity * self.limits.max_position_pct / Decimal(100) / plan.entry
        by_cash = account.cash / plan.entry
        qty = min(by_risk, by_position, by_cash)
        return max(int(qty.to_integral_value(rounding=ROUND_DOWN)), 0)

    def evaluate(
        self,
        plan: TradePlan,
        ctx: RiskContext,
        *,
        fixed_quantity: int | None = None,
        exclude_intent_id: str | None = None,
    ) -> RiskDecision:
        """Check a plan. Pass `fixed_quantity` when re-checking an existing intent."""
        lim = self.limits
        sized = self.size(plan, ctx.account)
        qty = fixed_quantity if fixed_quantity is not None else sized
        risk_amount = plan.risk_per_share * qty
        position_value = plan.entry * qty
        others = [i for i in ctx.open_intents if i.status.is_open and i.id != exclude_intent_id]

        checks: list[RiskCheck] = []

        def check(name: str, passed: bool, detail: str) -> None:
            checks.append(RiskCheck(name=name, passed=passed, detail=detail))

        check(
            "kill_switch",
            not ctx.kill_switch_on,
            f"Kill switch is ON ({ctx.kill_switch_reason})" if ctx.kill_switch_on else "off",
        )
        check("long_only", plan.side is Side.BUY, f"side={plan.side.value}")

        if lim.allowed_symbols:
            ok = plan.symbol in {s.upper() for s in lim.allowed_symbols}
            check("symbol_allowed", ok, "on allow list" if ok else "not on allow list")
        blocked = plan.symbol in {s.upper() for s in lim.blocked_symbols}
        check("symbol_not_blocked", not blocked, "blocked symbol" if blocked else "ok")

        rr = plan.reward_risk.quantize(Decimal("0.01"))
        check(
            "reward_risk",
            plan.reward_risk >= lim.min_reward_risk,
            f"{rr} (min {lim.min_reward_risk})",
        )

        check("size_at_least_one", qty >= 1, f"{qty} shares")
        if fixed_quantity is not None:
            check(
                "size_unchanged",
                fixed_quantity <= sized,
                f"approved {fixed_quantity}, limits now allow {sized}",
            )
        check(
            "max_loss_per_trade",
            risk_amount <= lim.max_loss_per_trade,
            f"{risk_amount} at risk (max {lim.max_loss_per_trade})",
        )
        check(
            "cash_available",
            position_value <= ctx.account.cash,
            f"needs {position_value}, cash {ctx.account.cash}",
        )

        loss_today = -ctx.account.realized_pnl_today
        check(
            "daily_loss",
            loss_today < lim.max_daily_loss,
            f"realised today {ctx.account.realized_pnl_today} (limit -{lim.max_daily_loss})",
        )
        check(
            "max_open_positions",
            len(others) < lim.max_open_positions,
            f"{len(others)} open or pending (max {lim.max_open_positions})",
        )
        dup = any(i.symbol == plan.symbol for i in others)
        check("no_duplicate_symbol", not dup, "already open or pending" if dup else "ok")
        check(
            "max_trades_per_day",
            ctx.approvals_today < lim.max_trades_per_day,
            f"{ctx.approvals_today} approved today (max {lim.max_trades_per_day})",
        )

        # The nearest upcoming date from either the plan (manual) or the calendar wins,
        # so a looked-up date can only make this check stricter.
        upcoming = sorted(d for d in (plan.next_earnings, ctx.earnings_date)
                          if d is not None and d >= ctx.today)
        if upcoming:
            days = (upcoming[0] - ctx.today).days
            in_window = days <= lim.earnings_blackout_days
            check(
                "earnings_blackout",
                not in_window,
                f"earnings in {days} days on {upcoming[0]} (blackout {lim.earnings_blackout_days})",
            )
        elif ctx.earnings_known_until is not None and ctx.earnings_known_until >= ctx.today:
            check("earnings_blackout", True, f"no earnings before {ctx.earnings_known_until}")
        else:
            note = f" ({ctx.earnings_note})" if ctx.earnings_note else ""
            check("earnings_blackout", True, f"earnings date unknown{note} - check manually")

        return RiskDecision(
            passed=all(c.passed for c in checks),
            quantity=qty,
            risk_amount=risk_amount,
            position_value=position_value,
            checks=checks,
        )
