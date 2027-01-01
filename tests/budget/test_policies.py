"""Smoke tests for BudgetPolicy — token cap enforcement."""

from __future__ import annotations

import pytest

from scaffold.budget.policies import BudgetPolicy
from scaffold.budget.tracker import BudgetTracker
from scaffold.core.config import BudgetConfig
from scaffold.core.models import TokenUsage
from scaffold.storage.database import Database


@pytest.fixture
async def db(tmp_path):
    database = Database(str(tmp_path / "test.db"))
    await database.initialize()
    yield database
    await database.close()


async def test_allowed_when_no_spend(db: Database) -> None:
    policy = BudgetPolicy(BudgetConfig(), db)
    decision = await policy.check_request_allowed("x")
    assert decision.allowed is True


async def test_refuses_when_token_cap_exceeded(db: Database) -> None:
    cfg = BudgetConfig(daily_agent_limits={"x": 100})
    policy = BudgetPolicy(cfg, db)
    tracker = BudgetTracker(db)

    await tracker.record_usage(
        "x",
        "req-1",
        TokenUsage(model="local-default", input_tokens=80, output_tokens=30),
    )

    decision = await policy.check_request_allowed("x")
    assert decision.allowed is False
    assert "token limit" in decision.reason


async def test_zero_limits_mean_unlimited(db: Database) -> None:
    policy = BudgetPolicy(BudgetConfig(global_daily_limit=0, global_monthly_limit=0), db)
    usage = TokenUsage(model="local-default", input_tokens=10**9, output_tokens=0)
    await BudgetTracker(db).record_usage("x", "req-1", usage)
    assert (await policy.check_request_allowed("x")).allowed is True
