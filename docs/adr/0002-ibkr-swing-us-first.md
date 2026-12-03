# ADR-0002: Interactive Brokers, swing trading, US stocks first

**Status:** accepted, 2026-12-03

## Context
The owner lives in Ireland and works during the US open (14:30 Irish time).
Zerodha/Kite covers only Indian markets. Alpaca live accounts are limited for
non-US residents. Trading 212's API is still in beta.

## Decision
- Broker: Interactive Brokers through `ib_async` and IB Gateway, paper account
  first.
- Style: swing / end-of-day. Setups are reviewed in the evening; entries are
  bracket orders whose stop and target are held by the broker.
- Market: US stocks only in v1. The broker interface keeps room for Kite later.

## Consequences
- No strategy may depend on watching the open or intraday ticks.
- Daily and hourly bars are enough for v1 data needs.
- IB Gateway must be running for live sync; the app must tolerate it being off.
