# TradeDesk architecture

TradeDesk is a local trading assistant for swing trading US stocks through
Interactive Brokers. It finds setups with your rules, explains them, checks them
against hard risk limits, and sends an order only after you approve that exact
order. The broker then holds the stop and target, so nothing has to run while
you are at work.

It is **not** an autonomous bot, a tip service or a price predictor.

## Design principles

1. **Safety is code, not prompts.** Risk limits, approvals and the kill switch
   are deterministic Python. No AI model can place, approve or size an order.
2. **Paper first.** `TRADING_MODE=paper` is the default. Live trading needs
   explicit configuration *and* the paper gate (see `docs/SAFETY.md`).
3. **One interface per boundary.** Brokers, data feeds and strategies sit behind
   small interfaces, so IBKR, Kite and the paper broker are interchangeable.
4. **Everything is journalled.** Every plan, risk decision, approval, order and
   fill is written to an append-only audit log.
5. **Modular monolith first.** One process, clear module boundaries, an
   in-process event bus. Modules can be split into services later without
   rewriting them (ADR-0001).
6. **Agent-friendly.** Each module has one owner directory, one spec and its own
   tests, so Claude and Gemini agents can work in parallel.

## How one trade flows

```
Market data ─▶ Scanner ─▶ TradePlan ─▶ AI analyst note (read-only)
                                   │
                                   ▼
                              Risk engine ── BLOCK ─▶ journal (reason)
                                   │ PASS
                                   ▼
                     OrderIntent (PENDING_APPROVAL, sized)
                                   │ you approve with confirm code
                                   ▼
                    Risk engine re-check at approval time
                                   │ PASS
                                   ▼
                  Broker adapter: bracket order (entry + stop + target)
                                   │
                                   ▼
                      Fills / positions ─▶ journal ─▶ dashboard, alerts
```

## Modules

| Module | Path | Responsibility | Status |
|---|---|---|---|
| Domain | `backend/src/tradedesk/domain` | Shared models: TradePlan, OrderIntent, Order, Fill, Position, Bar | Phase 0 ✅ |
| Core | `backend/src/tradedesk/core` | Event bus, clock, IDs | Phase 0 ✅ |
| Config | `backend/src/tradedesk/config.py` | Settings from `.env`, risk limits | Phase 0 ✅ |
| Risk | `backend/src/tradedesk/risk` | Position sizing and PASS/BLOCK rules | Phase 0 ✅ |
| Execution | `backend/src/tradedesk/execution` | Approval workflow, broker interface, paper broker | Phase 0 ✅ |
| Safety | `backend/src/tradedesk/safety` | Kill switch, trading-mode guard | Phase 0 ✅ |
| Journal | `backend/src/tradedesk/journal` | SQLite audit log and order-intent store | Phase 0 ✅ |
| API | `backend/src/tradedesk/api` | FastAPI app used by the dashboard and MCP server | Phase 0 ✅ |
| Brokers/IBKR | `backend/src/tradedesk/brokers/ibkr` | IBKR adapter via `ib_async` (paper only) | Phase 1 ✅ connected to paper; test order pending USD cash |
| Market data | `backend/src/tradedesk/data` | Historical bars, earnings calendar, storage | Phase 1 ✅ bars, calendar, Parquet store, quality checks, earnings dates (Finnhub) (spec: `docs/specs/market-data.md`) |
| Strategy | `backend/src/tradedesk/strategy` | Rule sets that turn bars into TradePlans | Phase 2: interface, indicators, `trend_pullback`, `breakout` (v1, v2), `earnings_drift` (v1, v2), `insider_cluster` (v1): all failed the pass marks; see `docs/research/log.md` (spec: `docs/specs/backtest.md`) |
| Backtest | `backend/src/tradedesk/backtest` | Walk-forward backtests with fees and slippage | Phase 2 ✅ engine, metrics, walk-forward, pass marks |
| Smart money | `backend/src/tradedesk/smartmoney` | SEC Form 4, Congress, NSE bulk/block deals as features | Phase 2: SEC Form 4 insider cluster buys ✅; Form 13F fund managers' big bets ✅ (spec: `docs/specs/smartmoney.md`) |
| Analyst | `backend/src/tradedesk/analyst` | Claude/Gemini notes on news and earnings (read-only) | Phase 3 |
| Alerts | `backend/src/tradedesk/alerts` | Telegram/email notifications | Phase 3 |
| MCP server | `backend/src/tradedesk/mcp` | Tools for Claude/JARVIS; calls the API, cannot approve | Phase 3 |
| Dashboard | `frontend/` | React + TypeScript UI | Phase 3 |
| Brokers/Kite | `backend/src/tradedesk/brokers/kite` | Indian markets via Kite Connect | Later |

## Dependency rules

- `domain` and `core` import nothing from other TradeDesk modules.
- `risk` depends only on `domain`, `core`, `config`.
- `execution` depends on `domain`, `core`, `risk`, `journal`, `safety`.
- Broker adapters implement `execution.broker.Broker` and depend only on
  `domain` and `core`.
- `api` wires everything together in `api/container.py`. Nothing else
  constructs services.
- The analyst and MCP modules may **read** through the API. They never call
  `approve` and never talk to a broker directly.

## Order-intent lifecycle

```
PENDING_APPROVAL ──approve──▶ APPROVED ──submit──▶ SUBMITTED ──▶ FILLED / CLOSED
       │                         │                     │
       ├──reject──▶ REJECTED     └─risk fails─▶ BLOCKED └─▶ CANCELLED / BROKER_REJECTED
       └──timeout─▶ EXPIRED
```

An approval must quote the intent's confirm code, which is derived from the
exact symbol, side, quantity, entry, stop and target. If anything changes, the
code changes and the old approval cannot be used.

## Data and storage

- SQLite (`data/tradedesk.db`) through SQLAlchemy 2.x. Postgres later only if
  needed.
- Money and prices use `Decimal`. Times are stored in UTC.
- Historical bars are Parquet files in `data/bars/{source}/{interval}/{SYMBOL}.parquet`.
  `Bar.ts` is when the bar closed (UTC), so backtests cannot look ahead.

## Running locally

See `README.md`. The API binds to `127.0.0.1` only and requires the
`X-API-Token` header for every route except `/health`.
