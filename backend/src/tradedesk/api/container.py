"""Composition root. The only place that constructs and wires services."""

from __future__ import annotations

import logging
from dataclasses import dataclass

from tradedesk.config import RiskLimits, Settings, TradingMode, assert_mode_allowed
from tradedesk.core.clock import Clock
from tradedesk.core.events import EventBus
from tradedesk.execution.broker import Broker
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

    if settings.trading_mode is TradingMode.PAPER:
        # Phase 1 replaces this with the IBKR adapter on the paper port.
        broker: Broker = PaperBroker(settings.paper_starting_cash, bus, clock)
    else:  # pragma: no cover - blocked by assert_mode_allowed
        raise RuntimeError("No live broker configured")

    execution = ExecutionService(settings=settings, limits=limits, risk=RiskEngine(limits),
                                 broker=broker, journal=journal, bus=bus,
                                 kill_switch=kill_switch, clock=clock)
    bus.publish("AppStarted", mode=settings.trading_mode.value, broker=broker.name)
    return Container(settings, limits, clock, bus, journal, kill_switch, broker, execution)
