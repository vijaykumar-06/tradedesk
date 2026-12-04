"""FastAPI app. Local only (127.0.0.1) and every route except /health needs X-API-Token."""

from __future__ import annotations

import hmac
import json
import logging
import re
from datetime import date, datetime
from decimal import Decimal

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, Field, ValidationError

from tradedesk import __version__
from tradedesk.api.container import Container, build_container
from tradedesk.data.sources import DAILY, INTERVALS, MarketDataError
from tradedesk.domain.models import Bar, IntentStatus, OrderIntent, TradePlan
from tradedesk.execution.broker import BrokerError
from tradedesk.execution.paper import PaperBroker
from tradedesk.execution.service import (
    ConfirmCodeMismatch,
    IntentNotFound,
    InvalidTransition,
)


class PlanIn(BaseModel):
    symbol: str = Field(min_length=1, max_length=12)
    entry: Decimal
    stop: Decimal
    target: Decimal
    strategy: str = "manual"
    rationale: str = ""
    next_earnings: date | None = None


class ApproveIn(BaseModel):
    confirm_code: str = Field(min_length=6, max_length=6)


class RejectIn(BaseModel):
    reason: str = ""


class KillSwitchIn(BaseModel):
    on: bool
    reason: str = ""


SYMBOL_RE = re.compile(r"^[A-Z][A-Z0-9.\-]{0,11}$")


class BarUpdateIn(BaseModel):
    interval: str = DAILY
    source: str = "ibkr"
    start: date | None = None
    end: date | None = None


class BarIn(BaseModel):
    symbol: str
    ts: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: int = 0


def create_app(container: Container | None = None) -> FastAPI:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    c = container or build_container()
    app = FastAPI(title="TradeDesk", version=__version__)
    app.state.container = c

    def require_token(x_api_token: str = Header(default="")) -> None:
        if not hmac.compare_digest(x_api_token, c.settings.api_token):
            raise HTTPException(status_code=401, detail="Missing or wrong X-API-Token")

    auth = [Depends(require_token)]

    @app.exception_handler(IntentNotFound)
    async def _not_found(_: Request, exc: IntentNotFound) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": f"Intent {exc} not found"})

    @app.exception_handler(InvalidTransition)
    async def _conflict(_: Request, exc: InvalidTransition) -> JSONResponse:
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    @app.exception_handler(ConfirmCodeMismatch)
    async def _bad_code(_: Request, exc: ConfirmCodeMismatch) -> JSONResponse:
        return JSONResponse(status_code=400, content={"detail": str(exc)})

    @app.exception_handler(BrokerError)
    async def _broker_down(_: Request, exc: BrokerError) -> JSONResponse:
        return JSONResponse(status_code=503, content={"detail": f"Broker unavailable: {exc}"})

    @app.exception_handler(MarketDataError)
    async def _bad_data(_: Request, exc: MarketDataError) -> JSONResponse:
        return JSONResponse(status_code=400, content={"detail": str(exc)})

    @app.get("/", include_in_schema=False)
    def root() -> RedirectResponse:
        return RedirectResponse(url="/docs")

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok", "version": __version__}

    @app.get("/status", dependencies=auth)
    def status() -> dict:
        ctx = c.execution.risk_context()
        return {
            "mode": c.settings.trading_mode.value,
            "broker": c.broker.name,
            "kill_switch": {"on": c.kill_switch.is_on, "reason": c.kill_switch.reason},
            "account": ctx.account.model_dump(mode="json"),
            "open_or_pending": len(ctx.open_intents),
            "approvals_today": ctx.approvals_today,
            "limits": c.limits.model_dump(mode="json"),
        }

    @app.post("/plans", dependencies=auth, status_code=201)
    def submit_plan(body: PlanIn) -> OrderIntent:
        try:
            plan = TradePlan(**body.model_dump())
        except ValidationError as exc:
            detail = json.loads(exc.json(include_url=False, include_context=False))
            raise HTTPException(status_code=422, detail=detail) from exc
        return c.execution.propose(plan)

    @app.get("/intents", dependencies=auth)
    def list_intents(status: IntentStatus | None = None, limit: int = 100) -> list[OrderIntent]:
        c.execution.expire_stale()
        return c.journal.list_intents([status] if status else None, limit=min(limit, 500))

    @app.get("/intents/{intent_id}", dependencies=auth)
    def get_intent(intent_id: str) -> OrderIntent:
        intent = c.journal.get_intent(intent_id)
        if intent is None:
            raise IntentNotFound(intent_id)
        return intent

    @app.post("/intents/{intent_id}/approve", dependencies=auth)
    def approve(intent_id: str, body: ApproveIn) -> OrderIntent:
        return c.execution.approve(intent_id, body.confirm_code)

    @app.post("/intents/{intent_id}/reject", dependencies=auth)
    def reject(intent_id: str, body: RejectIn) -> OrderIntent:
        return c.execution.reject(intent_id, body.reason)

    @app.post("/intents/{intent_id}/cancel", dependencies=auth)
    def cancel(intent_id: str) -> OrderIntent:
        return c.execution.cancel(intent_id)

    @app.get("/positions", dependencies=auth)
    def positions() -> list[dict]:
        return [p.model_dump(mode="json") for p in c.broker.positions()]

    @app.get("/orders", dependencies=auth)
    def orders(intent_id: str | None = None) -> list[dict]:
        return [o.model_dump(mode="json") for o in c.broker.orders(intent_id)]

    @app.post("/kill-switch", dependencies=auth)
    def kill_switch(body: KillSwitchIn) -> dict:
        if body.on:
            c.kill_switch.turn_on(body.reason)
        else:
            c.kill_switch.turn_off()
        return {"on": c.kill_switch.is_on, "reason": c.kill_switch.reason}

    @app.get("/audit", dependencies=auth)
    def audit(limit: int = 100) -> list[dict]:
        return c.journal.audit(limit=min(limit, 1000))

    @app.get("/bars/{symbol}", dependencies=auth)
    def bars(symbol: str, interval: str = DAILY, source: str = "ibkr",
             start: date | None = None, end: date | None = None, limit: int = 500) -> dict:
        """Stored bars (newest `limit`), read from the local store only."""
        if interval not in INTERVALS:
            raise HTTPException(status_code=400, detail=f"interval must be one of {list(INTERVALS)}")
        rows = c.market_data.bars(symbol, interval, source, start, end)[-max(1, min(limit, 5000)):]
        return {"symbol": symbol.upper(), "interval": interval, "source": source,
                "count": len(rows), "bars": [b.model_dump(mode="json") for b in rows]}

    @app.post("/bars/{symbol}/update", dependencies=auth)
    def update_bars(symbol: str, body: BarUpdateIn) -> dict:
        """Fetch missing bars from the source, check them and save them."""
        if body.interval not in INTERVALS:
            raise HTTPException(status_code=400, detail=f"interval must be one of {list(INTERVALS)}")
        result = c.market_data.update(symbol, body.interval, body.source, body.start, body.end)
        return {"ok": result.ok, "summary": result.summary(), "fetched": result.fetched,
                "written": result.written, "error": result.error,
                "issues": [vars(i) | {"day": str(i.day)} for i in
                           (result.report.issues if result.report else [])]}

    @app.get("/earnings/{symbol}", dependencies=auth)
    def earnings(symbol: str) -> dict:
        """Next earnings date as the risk engine sees it."""
        if not SYMBOL_RE.match(symbol.upper()):
            raise HTTPException(status_code=400, detail="Invalid symbol")
        today = c.clock.trading_day()
        found = c.execution.earnings.lookup(symbol, today)
        days = (found.next_date - today).days if found.next_date else None
        return {"symbol": found.symbol, "next_date": found.next_date, "hour": found.hour,
                "days_away": days, "known_until": found.known_until, "known": found.known,
                "in_blackout": days is not None and days <= c.limits.earnings_blackout_days,
                "summary": found.describe()}

    @app.post("/paper/bars", dependencies=auth)
    def paper_bar(body: BarIn) -> dict:
        """Feed a price bar to the paper broker (simulation and testing only)."""
        if not isinstance(c.broker, PaperBroker):
            raise HTTPException(status_code=400, detail="Only available with the paper broker")
        fills = c.broker.on_bar(Bar(**body.model_dump()))
        return {"fills": [f.model_dump(mode="json") for f in fills]}

    return app
