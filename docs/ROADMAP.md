# Roadmap

Each phase ends with a working, tested app. "Done when" is the acceptance test.

| Phase | Scope | Done when |
|---|---|---|
| **0. Foundation** ✅ | Repo, docs, domain models, event bus, config, risk engine, approval workflow, paper broker, journal, API, tests, CI | `pytest` passes; a plan can be submitted, approved and filled by the paper broker through the API |
| **1. Broker and data** | IBKR adapter (paper port only), market-data module (daily/hourly bars, earnings dates), bar storage, reconciliation of positions/orders with IBKR | A test bracket order placed through the API appears in the IBKR paper account and fills/positions sync back into the journal |
| **2. Strategy and research** | Strategy interface, 2 swing rule sets ported from `option_bot`, smart-money features (Form 4 cluster buys, NSE bulk deals later), walk-forward backtester with fees and slippage, `ml_lab` port | Backtests over 3–5 years meet pass marks written down *before* running them |
| **3. Assistant** | Evening scanner job, AI analyst notes (Claude/Gemini, read-only), React dashboard, MCP server for Claude/JARVIS, Telegram/email alerts | The full evening routine works end to end on paper |
| **4. Paper trading** | No new features; daily use, bug fixes, weekly review reports | Paper gate passes (see `SAFETY.md`) |
| **5. Small live** | Enable live mode behind the gate, small fixed size, approval per order | Monthly review shows behaviour matches paper |
| Later | Kite/NSE support, ML filter trained on journal data, more automation if results justify it | — |

## Working with agents

Split work by module. One agent per module directory, each working from the
module's spec in `docs/specs/` and keeping that module's tests green. Shared
files (`domain/models.py`, `api/container.py`) are changed by one agent at a time.
