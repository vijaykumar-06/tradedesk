"""Day-by-day portfolio backtest using the live risk engine and the paper fill rules.

Timeline for each session `d`:
  1. Pending entries (planned the evening before) fill if the low reaches the
     limit, at min(open, limit). A gap below the limit fills at the open.
  2. Open positions flagged by the strategy's exit signal the evening before
     are sold at the open, less slippage. Then: stop first (pessimistic), at min(open, stop) less
     slippage; else target at max(open, target); else a time exit at the close
     after `max_hold_days` sessions. On the entry day only the stop counts: the
     low may have come after the fill, the high may have come before it.
  3. Unfilled entries expire after `entry_valid_days` sessions.
  4. Equity is marked at the close.
  5. Strategies with `exit_signal` are asked about each open position, and those
     with `trail_stop` may raise (never lower) its stop for the next session; those
     with `needs_market` get the market index (SPY) up to `d` as `strategy.market`.
     The strategy scans each symbol's bars up to and including `d`; signals go
     through `RiskEngine.evaluate` exactly as in live trading (sizing, max
     positions, duplicates, trades per day, daily loss, reward/risk, cash).

Costs: IBKR fixed pricing ($0.005/share, $1 minimum, 1% of value maximum) on
every fill, plus `slippage_bps` on stop, time and end-of-test exits. Limit
fills get no slippage. Not modelled: historical earnings blackout (no free
history of earnings dates), dividends, short-sale rules (long-only anyway).
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from tradedesk.config import RiskLimits
from tradedesk.data.calendar import UsEquityCalendar, session_date
from tradedesk.domain.models import (
    AccountSnapshot,
    Bar,
    IntentStatus,
    OrderIntent,
    RiskDecision,
    TradePlan,
)
from tradedesk.risk.engine import RiskContext, RiskEngine
from tradedesk.strategy.base import BarView, Strategy

CENT = Decimal("0.0001")
ZERO = Decimal(0)


def ibkr_fee(quantity: int, price: Decimal) -> Decimal:
    """IBKR Pro fixed: $0.005/share, minimum $1, maximum 1% of trade value."""
    fee = max(Decimal("1"), Decimal("0.005") * quantity)
    return min(fee, Decimal("0.01") * quantity * price).quantize(CENT, ROUND_HALF_UP)


@dataclass
class BacktestConfig:
    start: date
    end: date
    starting_cash: Decimal = Decimal("10000")
    limits: RiskLimits = field(default_factory=lambda: RiskLimits(_env_file=None))
    slippage_bps: Decimal = Decimal("5")
    entry_valid_days: int = 1
    max_hold_days: int = 20


@dataclass
class Trade:
    symbol: str
    strategy: str
    signal_day: date
    entry_day: date
    entry_price: Decimal
    quantity: int
    stop: Decimal
    target: Decimal
    exit_day: date
    exit_price: Decimal
    exit_reason: str  # stop | target | time | end
    commission: Decimal
    pnl: Decimal  # after commissions and slippage
    hold_days: int

    @property
    def initial_risk(self) -> Decimal:
        return (self.entry_price - self.stop) * self.quantity

    @property
    def r_multiple(self) -> Decimal:
        risk = self.initial_risk
        return (self.pnl / risk).quantize(Decimal("0.001")) if risk > 0 else ZERO


@dataclass
class BacktestResult:
    strategy: str
    config: BacktestConfig
    trades: list[Trade]
    equity: list[tuple[date, Decimal]]
    signals: int = 0
    blocked: Counter = field(default_factory=Counter)  # first failing risk check -> count
    unfilled: int = 0  # entries that expired without filling
    params: dict = field(default_factory=dict)


@dataclass
class _Open:
    plan: TradePlan
    intent: OrderIntent
    quantity: int
    signal_day: date
    entry_day: date | None = None
    entry_index: int = 0
    entry_price: Decimal = ZERO
    entry_fee: Decimal = ZERO
    sessions_left: int = 0  # for pending entries
    held: int = 0
    exit_at_open: bool = False  # strategy exit signal at the previous close
    stop: Decimal = ZERO  # current stop; starts at plan.stop, a trailing stop only raises it


class Backtester:
    def __init__(self, strategy: Strategy, bars_by_symbol: dict[str, list[Bar]],
                 config: BacktestConfig, calendar: UsEquityCalendar | None = None,
                 market: list[Bar] | None = None) -> None:
        self.strategy = strategy
        self.config = config
        self.calendar = calendar or UsEquityCalendar()
        self.risk = RiskEngine(config.limits)
        self.bars = {s.upper(): sorted(b, key=lambda x: x.ts) for s, b in bars_by_symbol.items()}
        self.index = {s: {session_date(b.ts): i for i, b in enumerate(bars)}
                      for s, bars in self.bars.items()}
        self.market = sorted(market or [], key=lambda x: x.ts)
        self.market_index = {session_date(b.ts): i for i, b in enumerate(self.market)}
        if getattr(strategy, "needs_market", False) and not self.market:
            raise ValueError(f"{getattr(strategy, 'name', 'strategy')} needs market (SPY) bars")

    def run(self) -> BacktestResult:
        cfg = self.config
        days = sorted({d for idx in self.index.values() for d in idx if cfg.start <= d <= cfg.end})
        result = BacktestResult(getattr(self.strategy, "name", "strategy"), cfg, [], [],
                                params=dict(getattr(self.strategy, "params", {}) or {}))
        cash = cfg.starting_cash
        pending: dict[str, _Open] = {}
        positions: dict[str, _Open] = {}
        last_close: dict[str, Decimal] = {}
        slip = cfg.slippage_bps / Decimal(10000)

        def close(sym: str, pos: _Open, day: date, day_i: int, price: Decimal, reason: str) -> Decimal:
            nonlocal cash
            price = price.quantize(CENT, ROUND_HALF_UP)
            fee = ibkr_fee(pos.quantity, price)
            cash += price * pos.quantity - fee
            pnl = (price - pos.entry_price) * pos.quantity - pos.entry_fee - fee
            assert pos.entry_day is not None
            result.trades.append(Trade(
                sym, result.strategy, pos.signal_day, pos.entry_day, pos.entry_price, pos.quantity,
                pos.plan.stop, pos.plan.target, day, price, reason, pos.entry_fee + fee,
                pnl.quantize(CENT, ROUND_HALF_UP), day_i - pos.entry_index))
            del positions[sym]
            return pnl

        for day_i, day in enumerate(days):
            realized_today = ZERO
            for sym in sorted(self.bars):
                i = self.index[sym].get(day)
                if i is None:
                    continue
                bar = self.bars[sym][i]
                last_close[sym] = bar.close

                entry = pending.get(sym)
                if entry is not None:
                    if bar.low <= entry.plan.entry:
                        price = min(bar.open, entry.plan.entry).quantize(CENT, ROUND_HALF_UP)
                        fee = ibkr_fee(entry.quantity, price)
                        del pending[sym]
                        if price * entry.quantity + fee <= cash:
                            cash -= price * entry.quantity + fee
                            entry.entry_day, entry.entry_index = day, day_i
                            entry.entry_price, entry.entry_fee = price, fee
                            entry.stop = entry.plan.stop
                            entry.intent = entry.intent.model_copy(update={"status": IntentStatus.FILLED})
                            positions[sym] = entry
                        else:
                            result.blocked["cash_at_fill"] += 1
                    else:
                        entry.sessions_left -= 1
                        if entry.sessions_left <= 0:
                            del pending[sym]
                            result.unfilled += 1

                pos = positions.get(sym)
                if pos is not None and pos.exit_at_open:
                    realized_today += close(sym, pos, day, day_i, bar.open * (1 - slip), "signal")
                    pos = None
                if pos is not None:
                    if bar.low <= pos.stop:
                        reason = "stop" if pos.stop == pos.plan.stop else "trail"
                        realized_today += close(sym, pos, day, day_i,
                                                min(bar.open, pos.stop) * (1 - slip), reason)
                    elif bar.high >= pos.plan.target and pos.entry_day != day:
                        # not on the entry day: the high may have come before the fill
                        realized_today += close(sym, pos, day, day_i,
                                                max(bar.open, pos.plan.target), "target")
                    else:
                        pos.held += 1
                        if pos.held >= cfg.max_hold_days:
                            realized_today += close(sym, pos, day, day_i, bar.close * (1 - slip), "time")

            equity = cash + sum(p.quantity * last_close[s] for s, p in positions.items())
            result.equity.append((day, equity.quantize(CENT, ROUND_HALF_UP)))

            if day_i == len(days) - 1:
                break
            self._set_market(day)
            self._exit_signals(day, positions)
            reserved = sum(p.plan.entry * p.quantity + ibkr_fee(p.quantity, p.plan.entry)
                           for p in pending.values())
            self._scan(day, equity, cash - reserved, realized_today, pending, positions, result)

        if days and positions:  # close what is still open at the last close
            last_i, last_day = len(days) - 1, days[-1]
            for sym, pos in list(positions.items()):
                close(sym, pos, last_day, last_i, last_close[sym] * (1 - slip), "end")
            result.equity[-1] = (last_day, cash.quantize(CENT, ROUND_HALF_UP))
        return result

    def _set_market(self, day: date) -> None:
        if getattr(self.strategy, "needs_market", False):
            i = self.market_index.get(day)
            # no market bar for the day: an empty view, so market filters say "no"
            self.strategy.market = BarView(self.market, 0 if i is None else i + 1)  # type: ignore[attr-defined]

    def _exit_signals(self, day: date, positions: dict[str, _Open]) -> None:
        exit_signal = getattr(self.strategy, "exit_signal", None)
        trail = getattr(self.strategy, "trail_stop", None)
        if exit_signal is None and trail is None:
            return
        for sym, pos in positions.items():
            i = self.index[sym].get(day)
            if i is None or pos.entry_day is None:
                continue
            view = BarView(self.bars[sym], i + 1)
            if exit_signal is not None:
                pos.exit_at_open = bool(exit_signal(sym, view, pos.entry_day))
            if trail is not None:
                new_stop = trail(sym, view, pos.entry_day, pos.stop)
                if new_stop is not None and new_stop > pos.stop:  # stops only ever move up
                    pos.stop = new_stop.quantize(CENT, ROUND_HALF_UP)

    def _scan(self, day: date, equity: Decimal, free_cash: Decimal, realized_today: Decimal,
              pending: dict[str, _Open], positions: dict[str, _Open], result: BacktestResult) -> None:
        signals = []
        for sym, bars in self.bars.items():
            i = self.index[sym].get(day)
            if i is None or i + 1 < self.strategy.warmup:
                continue
            signal = self.strategy.scan(sym, BarView(bars, i + 1))
            if signal is not None:
                signals.append(signal)
        signals.sort(key=lambda s: (-s.score, s.plan.symbol))
        result.signals += len(signals)

        approved_today = 0
        for signal in signals:
            open_intents = [p.intent for p in (*positions.values(), *pending.values())]
            ctx = RiskContext(
                account=AccountSnapshot(equity=equity, cash=free_cash, realized_pnl_today=realized_today),
                today=day, open_intents=open_intents, approvals_today=approved_today)
            decision = self.risk.evaluate(signal.plan, ctx)
            if not decision.passed:
                result.blocked[decision.failures[0].name] += 1
                continue
            plan, qty = signal.plan, decision.quantity
            pending[plan.symbol] = _Open(plan, self._intent(plan, decision, day), qty, day,
                                         sessions_left=self.config.entry_valid_days)
            free_cash -= plan.entry * qty + ibkr_fee(qty, plan.entry)
            approved_today += 1

    def _intent(self, plan: TradePlan, decision: RiskDecision, day: date) -> OrderIntent:
        at = self.calendar.session_close(day)
        return OrderIntent(plan=plan, quantity=decision.quantity, status=IntentStatus.SUBMITTED,
                           risk=decision, confirm_code="BTEST0", created_at=at,
                           expires_at=at + timedelta(days=1), approved_at=at)
