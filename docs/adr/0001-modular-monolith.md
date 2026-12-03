# ADR-0001: Modular monolith with an in-process event bus

**Status:** accepted, 2026-12-03

## Context
TradeDesk is built and run by one developer with AI agents, on one laptop. It
needs clear boundaries so agents can work in parallel, but not the operational
cost of separate services, message brokers and deployments.

## Decision
One Python process. Modules communicate through typed service interfaces and an
in-process event bus (`core/events.py`). Each module owns its directory, spec
and tests. Wiring happens only in `api/container.py`.

## Consequences
- Simple to run (`uvicorn`), debug and test.
- A module can later move to its own process by replacing the in-process bus
  with Redis/NATS behind the same `EventBus` interface.
- Long-running jobs (scanner, data downloads) run as scheduled tasks inside the
  process in Phase 3; a separate worker only if they become slow.
