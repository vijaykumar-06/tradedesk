"""Composition root. The only place that constructs and wires services."""

from __future__ import annotations

import logging
from dataclasses import dataclass

from tradedesk.config import BrokerKind, RiskLimits, Settings, TradingMode, assert_mode_allowed
from tradedesk.core.clock import Clock
from tradedesk.core.events import EventBus
from tradedesk.execution.broker import Broker, BrokerError
from tradedesk.execution.paper import PaperBroker
from tradedesk.execution.service import ExecutionService
from tradedesk.journal.store import Journal
from tradedesk.risk.engine import RiskEngine
from tradedesk.safety.killswitch import KillSwitch

log = logging.getLogger("tradedesk")


@dataclass
class Container:
    settings: Settings
    limits: RiskLimits
    clock: Clock
    bus: EventBus
    journal: Journal
    kill_switch: KillSwitch
    broker: Broker
    execution: ExecutionService


def build_container(settings: Settings | None = None, limits: RiskLimits | None = None,
                    clock: Clock | None = None, database_url: str | None = None) -> Container:
    settings = settings or Settings()
    limits = limits or RiskLimits()
    clock = clock or Clock()
    assert_mode_allowed(settings)
    settings.data_dir.mkdir(parents=True, exist_ok=True)

    bus = EventBus()
    journal = Journal(database_url or settings.database_url)
    bus.subscribe("*", journal.record)
    bus.subscribe("*", lambda e: log.info("event %s %s", e.type, e.payload))

    kill_switch = KillSwitch(settings.kill_switch_file, bus)

    if settings.trading_mode is not TradingMode.PAPER:  # pragma: no cover - blocked above
        raise RuntimeError("No live broker configured")
    broker: Broker
    if settings.broker is BrokerKind.IBKR:
        broker = _build_ibkr(settings, bus, clock, journal)
    else:
        broker = PaperBroker(settings.paper_starting_cash, bus, clock)

    execution = ExecutionService(settings=settings, limits=limits, risk=RiskEngine(limits),
                                 broker=broker, journal=journal, bus=bus,
                                 kill_switch=kill_switch, clock=clock)
    bus.publish("AppStarted", mode=settings.trading_mode.value, broker=broker.name)
    if settings.broker is BrokerKind.IBKR:
        try:
            broker.connect()  # type: ignore[attr-defined]
        except BrokerError as exc:  # app still starts; endpoints return 503 until connected
            log.warning("IBKR not connected at startup: %s", exc)
    return Container(settings, limits, clock, bus, journal, kill_switch, broker, execution)


def _build_ibkr(settings: Settings, bus: EventBus, clock: Clock, journal: Journal) -> Broker:
    from tradedesk.brokers.ibkr.adapter import IbkrBroker
    from tradedesk.brokers.ibkr.guards import check_port
    from tradedesk.brokers.ibkr.session import IbkrSession
    from tradedesk.data.fx import EcbFxSource

    check_port(settings.ibkr_port, settings.trading_mode)  # fail fast on a live port
    session = IbkrSession()
    return IbkrBroker(session, settings, bus, clock,
                      known_intent=lambda intent_id: journal.get_intent(intent_id) is not None,
                      fx_fallback=EcbFxSource().base_per_usd)
