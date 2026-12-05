# TradeDesk

A local trading assistant for swing trading US stocks through Interactive
Brokers. It turns trade plans into sized, risk-checked orders that go to the
broker only after you approve the exact order.

> Paper trading only in this version. Not financial advice. Most traders lose
> money; this software enforces your rules, it does not find an edge for you.

## Status
**Phase 0 – Foundation: done.** Domain models, event bus, risk engine, approval
workflow with confirm codes, paper broker with bracket orders, SQLite journal and
audit log, kill switch, FastAPI API, 31 tests, CI.
**Phase 1 – IBKR adapter and market data: done** (paper only). Connected to
the IBKR paper account; historical bars, US trading calendar, Parquet store and
data-quality checks, earnings dates for the blackout rule.
**Phase 2 – Strategy and research: in progress.** Backtester with walk-forward
testing and pre-registered pass marks (`docs/research/pass-marks.md`); rule sets next.

See `docs/ARCHITECTURE.md`, `docs/SAFETY.md` and `docs/ROADMAP.md`.

## Quick start (Windows PowerShell)

```powershell
cd backend
python -m venv .venv          # Python 3.11+ (3.13 is fine)
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
pytest

# configure
Copy-Item ..\.env.example .env
python -c "import secrets; print(secrets.token_urlsafe(32))"   # paste into TRADEDESK_API_TOKEN in .env

# run the API (local only)
uvicorn tradedesk.api.app:create_app --factory --host 127.0.0.1 --port 8800
```

Open http://127.0.0.1:8800/docs for the interactive API page. Each route there
has an `x-api-token` field: paste your token into it before clicking Execute.

In a second PowerShell window:

```powershell
cd backend
.\.venv\Scripts\Activate.ps1
python scripts\demo_flow.py
```

The demo proposes a made-up `DEMO` trade, shows the risk result and confirm code,
asks you to type the code, then feeds two price bars to the paper broker so you
can watch the entry and target fill and the P&L land in the journal.

## Connecting to Interactive Brokers (paper)

1. Install IB Gateway (Stable), log in with your **paper** username, choose
   *IB API* and *Paper Trading*.
2. In IB Gateway → Configure → Settings → API → Settings: socket port **4002**,
   *Allow connections from localhost only* ticked, add `127.0.0.1` to Trusted
   IPs. Leave *Read-Only API* ticked until you run the test order.
3. In `backend/.env` set `BROKER=ibkr`.
4. Check the connection (read-only):
   ```powershell
   python scripts\ibkr_smoke_test.py
   ```
5. Optional: untick *Read-Only API* and run
   `python scripts\ibkr_smoke_test.py --test-order` to send one far-away paper
   order through the approval flow and cancel it.

TradeDesk refuses live ports (4001/7496) and any account that does not start
with `DU` (IBKR paper accounts).

## Price history

```powershell
cd C:\Users\vijay\Source\tradedesk\backend
.\.venv\Scripts\Activate.ps1
python scripts\fetch_bars.py AAPL MSFT NVDA            # IBKR daily bars (IB Gateway running)
python scripts\fetch_bars.py AAPL --interval 1h        # IBKR hourly bars, last year
python scripts\fetch_bars.py AAPL --source research --start 2005-01-01   # Tiingo, adjusted
python scripts\fetch_bars.py --check AAPL              # re-check what is stored
```

- IBKR bars are raw prices and the only ones used for plans and orders.
- Research bars come from [Tiingo](https://www.tiingo.com) (free account; put
  the token in `TIINGO_API_KEY` in `backend/.env`). They are adjusted for splits
  and dividends and are for backtests only.
- Files: `backend/data/bars/{source}/{interval}/{SYMBOL}.parquet` (not in git).

## Earnings dates

The risk engine blocks new entries within `RISK_EARNINGS_BLACKOUT_DAYS` of
earnings. Dates come from [Finnhub](https://finnhub.io/register) (free key in
`FINNHUB_API_KEY`). Without a key every plan says "earnings date unknown - check
manually".

```powershell
python scripts\earnings.py AAPL MSFT NVDA
```
- The first IBKR run downloads 10 years of daily bars; later runs fetch only
  what is new. IBKR allows about 60 history requests per 10 minutes, so large
  backfills pause by themselves.

## Backtesting

```powershell
python scripts\backtest.py --list            # registered strategies
python scripts\backtest.py NAME              # walk-forward test, judged against the pass marks
python scripts\backtest.py NAME --simple     # one quick in-sample run (not judged)
```

Backtests replay stored IBKR daily bars through the live risk engine with IBKR
commissions and cautious fill rules. See `docs/specs/backtest.md`.

## Insider buying data (SEC)

```powershell
python scripts\insider_data.py                          # needs SEC_USER_AGENT in backend\.env
python scripts\fetch_bars.py --file data\sec\universe.txt
python scripts\backtest.py insider_cluster
```

See `docs/specs/smartmoney.md`.

## API

| Method | Path | Purpose |
|---|---|---|
| GET | `/health` | Liveness (no token) |
| GET | `/status` | Mode, account, kill switch, limits |
| POST | `/plans` | Submit a trade plan → risk check → intent |
| GET | `/intents` | List intents (filter `?status=PENDING_APPROVAL`) |
| POST | `/intents/{id}/approve` | Approve with `{"confirm_code": "ABC123"}` |
| POST | `/intents/{id}/reject` | Reject |
| POST | `/intents/{id}/cancel` | Cancel a submitted bracket before entry fills |
| GET | `/positions`, `/orders` | Broker state |
| POST | `/kill-switch` | `{"on": true, "reason": "..."}` |
| GET | `/audit` | Append-only event log |
| GET | `/bars/{symbol}` | Stored bars (`?interval=1d&source=ibkr&start=2026-01-01`) |
| POST | `/bars/{symbol}/update` | Fetch missing bars, check and save them |
| GET | `/earnings/{symbol}` | Next earnings date and whether it is in the blackout |
| POST | `/paper/bars` | Feed a bar to the paper broker (simulation only) |

## Emergency stop
Create a file called `STOP_TRADING` in the data folder (`backend/data/`), or
`POST /kill-switch {"on": true}`. All new plans and approvals are blocked.

## Project layout
```
AGENTS.md / CLAUDE.md / GEMINI.md   rules for coding agents
docs/                               architecture, safety, roadmap, ADRs, module specs
backend/src/tradedesk/              Python package (one folder per module)
backend/tests/                      pytest suite
backend/scripts/                    demo and manual scripts
frontend/                           React dashboard (Phase 3)
```
