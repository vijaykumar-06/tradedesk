# Safety rules

These rules are enforced in code. Changing any of them needs a written reason in
an ADR (`docs/adr/`) and a test that proves the new behaviour.

## Non-negotiable

1. **No order without an approved intent.** `ExecutionService.submit` only
   accepts intents in `APPROVED` state. There is no code path from a strategy,
   the analyst or the MCP server to a broker.
2. **Approval quotes the confirm code.** The code is a hash of symbol, side,
   quantity, entry, stop and target. A changed order needs a new approval.
3. **Risk is re-checked at approval time.** Account state may have changed since
   the plan was made.
4. **Every entry has a stop.** Plans without a stop are blocked.
5. **Long only, cash only in v1.** No short selling, options or margin.
6. **Kill switch.** When on, every new plan and approval is blocked. It can be
   turned on by API, by creating a file named `STOP_TRADING` in the data
   folder, or by the daily-loss rule.
7. **Paper by default.** `TRADING_MODE=live` additionally needs
   `LIVE_TRADING_CONFIRMED=true`. In Phase 0 and 1, live mode refuses to start.
8. **Secrets stay in `.env`.** Never commit keys, tokens or account numbers;
   never paste them into an AI chat.
9. **Local only.** The API listens on 127.0.0.1 and requires `X-API-Token`.

## Default risk limits (`.env`)

| Setting | Default | Meaning |
|---|---|---|
| `RISK_MAX_LOSS_PER_TRADE` | 50 | Max loss in account currency if the stop is hit |
| `RISK_MAX_DAILY_LOSS` | 150 | Realised loss today that blocks new trades |
| `RISK_MAX_OPEN_POSITIONS` | 3 | Open positions plus pending orders |
| `RISK_MAX_POSITION_PCT` | 20 | Max share of equity in one position |
| `RISK_MIN_REWARD_RISK` | 1.5 | Target distance ÷ stop distance |
| `RISK_MAX_TRADES_PER_DAY` | 3 | Approved orders per day |
| `RISK_EARNINGS_BLACKOUT_DAYS` | 3 | No entries this close to earnings (nearest of the plan's date and the Finnhub calendar; checked at proposal and again at approval) |

## Paper gate before live (Phase 5)

Live mode will only be allowed once the journal shows at least:
8 weeks of paper trading, 30 closed trades, a max drawdown under your limit and
no unresolved errors. The exact numbers are set in `.env` before paper trading
starts, not after.
