from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from tradedesk.api.app import create_app
from tradedesk.api.container import build_container
from tradedesk.config import RiskLimits, Settings
from tradedesk.core.clock import FixedClock

TOKEN = "test-token"


@pytest.fixture
def clock() -> FixedClock:
    # Tuesday 2 Dec 2026, 18:00 Dublin (13:00 New York)
    return FixedClock(datetime(2026, 12, 2, 18, 0, tzinfo=UTC))


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(TRADEDESK_API_TOKEN=TOKEN, TRADEDESK_DATA_DIR=tmp_path, _env_file=None,
                    paper_starting_cash=Decimal("10000"))


@pytest.fixture
def limits() -> RiskLimits:
    return RiskLimits(max_loss_per_trade=Decimal("50"), max_daily_loss=Decimal("150"),
                      max_open_positions=3, max_position_pct=Decimal("20"),
                      min_reward_risk=Decimal("1.5"), max_trades_per_day=3,
                      earnings_blackout_days=3, _env_file=None)


@pytest.fixture
def container(settings, limits, clock):
    return build_container(settings=settings, limits=limits, clock=clock)


@pytest.fixture
def client(container) -> TestClient:
    return TestClient(create_app(container), headers={"X-API-Token": TOKEN})
