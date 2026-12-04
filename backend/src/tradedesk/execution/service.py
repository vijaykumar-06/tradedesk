"""Execution service: the only code path from a TradePlan to a broker order.

propose(plan)  -> risk check -> OrderIntent (PENDING_APPROVAL or BLOCKED)
approve(id, code) -> confirm code match -> risk re-check -> broker bracket
"""

from __future__ import annotations

import logging
from datetime import timedelta
from decimal import Decimal

from tradedesk.config import RiskLimits, Settings
from tradedesk.core.clock import NEW_YORK, Clock
from tradedesk.core.events import Event, EventBus
from tradedesk.data.earnings import EarningsCalendar, EarningsLookup, NoEarningsCalendar
from tradedesk.domain.models import (
    IntentStatus,
    OrderIntent,
    OrderKind,
    TradePlan,
    confirm_code,
)
from tradedesk.execution.broker import Broker, BrokerError
from tradedesk.journal.store import Journal
from tradedesk.risk.engine import RiskContext, RiskEngine
from tradedesk.safety.killswitch import KillSwitch

log = logging.getLogger(__name__)


class ExecutionError(RuntimeError):
    pass


class IntentNotFound(ExecutionError):
    pass


class InvalidTransition(ExecutionError):
    pass


class ConfirmCodeMismatch(ExecutionError):
    pass


class ExecutionService:
    def __init__(self, *, settings: Settings, limits: RiskLimits, risk: RiskEngine,
                 broker: Broker, journal: Journal, bus: EventBus, kill_switch: KillSwitch,
                 clock: Clock, earnings: EarningsCalendar | None = None) -> None:
        self.settings = settings
        self.limits = limits
        self.risk = risk
        self.broker = broker
        self.journal = journal
        self.bus = bus
        self.kill_switch = kill_switch
        self.clock = clock
        self.earnings = earnings or NoEarningsCalendar()
        bus.subscribe("OrderFilled", self._on_fill)
        bus.subscribe("BrokerOrderCancelled", self._on_broker_cancel)

    # ---- Commands ---------------------------------------------------------
    def propose(self, plan: TradePlan) -> OrderIntent:
        self.expire_stale()
        ctx = self._context(plan.symbol)
        if plan.next_earnings is None and ctx.earnings_date is not None:
            plan = plan.model_copy(update={"next_earnings": ctx.earnings_date})  # for the record
        decision = self.risk.evaluate(plan, ctx)
        now = self.clock.now()
        intent = OrderIntent(
            plan=plan,
            quantity=decision.quantity,
            status=IntentStatus.PENDING_APPROVAL if decision.passed else IntentStatus.BLOCKED,
            status_reason=decision.summary(),
            risk=decision,
            confirm_code=confirm_code(plan.symbol, plan.side, decision.quantity, plan.entry,
                                      plan.stop, plan.target),
            created_at=now,
            expires_at=now + timedelta(minutes=self.settings.approval_ttl_minutes),
        )
        self.journal.save_intent(intent)
        self.bus.publish("IntentProposed", intent_id=intent.id, symbol=plan.symbol,
                         status=intent.status.value, reason=intent.status_reason,
                         strategy=plan.strategy)
        return intent

    def approve(self, intent_id: str, code: str) -> OrderIntent:
        self.expire_stale()
        intent = self._get(intent_id)
        if intent.status is not IntentStatus.PENDING_APPROVAL:
            raise InvalidTransition(f"Intent is {intent.status.value}, not PENDING_APPROVAL")
        if code.strip().upper() != intent.confirm_code:
            self.bus.publish("ApprovalCodeMismatch", intent_id=intent_id)
            raise ConfirmCodeMismatch("Confirm code does not match this exact order")

        decision = self.risk.evaluate(intent.plan, self._context(intent.plan.symbol),
                                      fixed_quantity=intent.quantity, exclude_intent_id=intent.id)
        if not decision.passed:
            intent = self._update(intent, IntentStatus.BLOCKED, decision.summary(), risk=decision)
            return intent

        intent = self._update(intent, IntentStatus.APPROVED, "approved by owner",
                              approved_at=self.clock.now(), risk=decision)
        try:
            orders = self.broker.submit_bracket(intent)
        except BrokerError as exc:
            return self._update(intent, IntentStatus.BROKER_REJECTED, str(exc))
        self.bus.publish("BracketSubmitted", intent_id=intent.id, broker=self.broker.name,
                         order_ids=[o.id for o in orders])
        return self._update(intent, IntentStatus.SUBMITTED, f"bracket sent to {self.broker.name}",
                            submitted_at=self.clock.now())

    def reject(self, intent_id: str, reason: str = "") -> OrderIntent:
        intent = self._get(intent_id)
        if intent.status is not IntentStatus.PENDING_APPROVAL:
            raise InvalidTransition(f"Intent is {intent.status.value}, not PENDING_APPROVAL")
        return self._update(intent, IntentStatus.REJECTED, reason or "rejected by owner")

    def cancel(self, intent_id: str) -> OrderIntent:
        intent = self._get(intent_id)
        if intent.status is not IntentStatus.SUBMITTED:
            raise InvalidTransition(f"Only SUBMITTED intents can be cancelled (is {intent.status.value})")
        try:
            self.broker.cancel_bracket(intent_id)
        except BrokerError as exc:
            raise InvalidTransition(str(exc)) from exc
        return self._update(intent, IntentStatus.CANCELLED, "cancelled by owner")

    def expire_stale(self) -> int:
        now = self.clock.now()
        expired = 0
        for intent in self.journal.list_intents([IntentStatus.PENDING_APPROVAL]):
            if intent.expires_at <= now:
                self._update(intent, IntentStatus.EXPIRED, "approval window passed")
                expired += 1
        return expired

    # ---- Queries ----------------------------------------------------------
    def risk_context(self) -> RiskContext:
        return self._context()

    # ---- Internals --------------------------------------------------------
    def _context(self, symbol: str | None = None) -> RiskContext:
        today = self.clock.trading_day()
        earnings = self._earnings(symbol, today) if symbol else None
        open_intents = self.journal.list_intents([s for s in IntentStatus if s.is_open])
        approvals_today = sum(
            1 for i in self.journal.list_intents(limit=500)
            if i.approved_at and i.approved_at.astimezone(NEW_YORK).date() == today
        )
        return RiskContext(
            account=self.broker.account(),
            today=today,
            open_intents=open_intents,
            approvals_today=approvals_today,
            kill_switch_on=self.kill_switch.is_on,
            kill_switch_reason=self.kill_switch.reason,
            earnings_date=earnings.next_date if earnings else None,
            earnings_known_until=earnings.known_until if earnings else None,
            earnings_note=earnings.error if earnings else "",
        )

    def _earnings(self, symbol: str, today) -> EarningsLookup:
        try:
            return self.earnings.lookup(symbol, today)
        except Exception as exc:  # a calendar problem must never break the risk check
            log.warning("earnings lookup failed for %s: %s", symbol, exc)
            return EarningsLookup(symbol.upper(), None, error="lookup failed")

    def _get(self, intent_id: str) -> OrderIntent:
        intent = self.journal.get_intent(intent_id)
        if intent is None:
            raise IntentNotFound(intent_id)
        return intent

    def _update(self, intent: OrderIntent, status: IntentStatus, reason: str, **fields) -> OrderIntent:
        updated = intent.model_copy(update={"status": status, "status_reason": reason, **fields})
        self.journal.save_intent(updated)
        self.bus.publish("IntentStatusChanged", intent_id=intent.id, symbol=intent.symbol,
                         old=intent.status.value, new=status.value, reason=reason)
        return updated

    def _on_fill(self, event: Event) -> None:
        p = event.payload
        intent = self.journal.get_intent(p["intent_id"])
        if intent is None:
            self.bus.publish("ReconciliationWarning", detail=f"fill for unknown intent {p['intent_id']}")
            return
        kind = OrderKind(p["kind"])
        if kind is OrderKind.ENTRY:
            self._update(intent, IntentStatus.FILLED, f"entry filled at {p['price']}")
            return
        pnl = Decimal(p["realized_pnl"]) if p.get("realized_pnl") else None
        self._update(intent, IntentStatus.CLOSED, f"{kind.value.lower()} filled at {p['price']}",
                     closed_at=self.clock.now(), realized_pnl=pnl)
        self._check_daily_loss()

    def _on_broker_cancel(self, event: Event) -> None:
        """The broker cancelled or rejected an entry we did not cancel ourselves."""
        intent = self.journal.get_intent(event.payload["intent_id"])
        if intent is not None and intent.status is IntentStatus.SUBMITTED:
            self._update(intent, IntentStatus.BROKER_REJECTED,
                         f"broker {event.payload.get('status')}: {event.payload.get('reason', '')}")

    def _check_daily_loss(self) -> None:
        realized = self.broker.account().realized_pnl_today
        if -realized >= self.limits.max_daily_loss and not self.kill_switch.is_on:
            self.kill_switch.turn_on(f"daily loss limit reached ({realized})")
