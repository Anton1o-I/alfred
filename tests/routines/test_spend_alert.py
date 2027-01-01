"""Spend alerts: one email per percentage per month, and none lost when sending fails."""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from alfred.routines.spend_alert import compose_alert, run_spend_alert
from scaffold.budget.gateway import MonthlySpend
from scaffold.core.config import BudgetConfig
from scaffold.notifications.models import NotificationResult
from scaffold.storage.database import Database


def _month(spent: float, month: str = "2027-01") -> MonthlySpend:
    return MonthlySpend(
        month=month,
        spent=spent,
        limit=20.0,
        resets_on=date(2027, 2, 1),
        by_app={"alfred": spent},
        by_model={"sonnet": spent},
    )


class FakeApp:
    def __init__(self, db: Database) -> None:
        self.db = db
        self.settings = SimpleNamespace(budget=BudgetConfig())
        self.gateway_spend = self.notification_service = self
        self.now: MonthlySpend | Exception = _month(0)
        self.sent: list[tuple[str, str]] = []
        self.email_works = True

    async def this_month(self) -> MonthlySpend:
        if isinstance(self.now, Exception):
            raise self.now
        return self.now

    async def send_to_user(self, user_id: str, body: str, subject: str) -> NotificationResult:
        if self.email_works:
            self.sent.append((user_id, subject))
        return NotificationResult(success=self.email_works, channel="email")


@pytest.fixture
async def app(tmp_path: Any) -> Any:
    db = Database(str(tmp_path / "test.db"))
    await db.initialize()
    yield FakeApp(db)
    await db.close()


async def test_each_percentage_is_emailed_once_a_month(app: FakeApp) -> None:
    for spent in (9.99, 10.0, 11.0, 16.0, 17.0, 20.0, 20.5):
        app.now = _month(spent)
        await run_spend_alert(app)
    assert app.sent == [
        ("primary", "AI spend is at 50%: $10.00 of $20.00"),
        ("primary", "AI spend is at 80%: $16.00 of $20.00"),
        ("primary", "AI spend limit reached: $20.00 of $20.00"),
    ]
    app.now = _month(10.0, month="2027-02")
    await run_spend_alert(app)
    assert len(app.sent) == 4


async def test_a_jump_past_several_percentages_is_one_email(app: FakeApp) -> None:
    app.now = _month(18.0)
    await run_spend_alert(app)
    await run_spend_alert(app)
    assert [subject for _, subject in app.sent] == ["AI spend is at 90%: $18.00 of $20.00"]


async def test_a_failed_email_is_tried_again(app: FakeApp) -> None:
    app.now = _month(10.0)
    app.email_works = False
    assert (await run_spend_alert(app))["status"] == "email_failed"
    app.email_works = True
    assert (await run_spend_alert(app))["status"] == "alerted"
    assert len(app.sent) == 1


async def test_gateway_down_is_reported_and_sends_nothing(app: FakeApp) -> None:
    app.now = httpx.ConnectError("down")
    assert await run_spend_alert(app) == {"status": "gateway_unavailable"}
    assert app.sent == []


def test_limit_email_says_what_stops_and_when_it_resets() -> None:
    _, body = compose_alert(_month(20.0))
    assert "Paid models are off until February 1" in body
    assert "alfred: $20.00" in body
