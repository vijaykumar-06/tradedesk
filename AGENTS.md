# Guide for AI coding agents (Claude, Gemini, others)

Read this file, `docs/ARCHITECTURE.md` and `docs/SAFETY.md` before changing code.

## Project
TradeDesk: a local trading assistant for swing trading US stocks through
Interactive Brokers. Python 3.11+ backend (FastAPI, SQLAlchemy, Pydantic v2) in
`backend/`, React + TypeScript dashboard in `frontend/` (Phase 3).

## Hard rules
1. Never weaken anything in `docs/SAFETY.md`: approvals, confirm codes, risk
   re-checks, kill switch, paper-by-default, long-only. If a task seems to need
   it, stop and ask the owner.
2. No code path may place, modify or approve an order except
   `execution.service.ExecutionService`. Strategies, the analyst and the MCP
   server produce `TradePlan`s or read data only.
3. Never add real keys, tokens, account numbers or personal data to the repo,
   tests or logs. Use `.env` (ignored by git) and `.env.example` placeholders.
4. Money and prices are `Decimal`. Times are timezone-aware UTC.
5. Stay inside your module's directory (see the module table in
   `docs/ARCHITECTURE.md`). Changes to `domain/models.py` or `api/container.py`
   need a note in your summary.
6. Every change ships with tests. Run `pytest` from `backend/` before finishing.
7. No network calls in unit tests. Use fakes.

## Commands
```bash
cd backend
pip install -e ".[dev]"
pytest
uvicorn tradedesk.api.app:create_app --factory --host 127.0.0.1 --port 8800
```

## Working on a module
1. Read its spec in `docs/specs/`.
2. Write or update tests first.
3. Implement behind the existing interface.
4. Update the module's status in `docs/ARCHITECTURE.md`.
