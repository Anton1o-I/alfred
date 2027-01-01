"""Overdue days as the briefing sees them, through a real database."""

from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from alfred.agents.tasks.store import ChoreStore

TZ = ZoneInfo("America/Denver")


class _Db:
    """The two read calls ChoreStore makes, over in-memory SQLite."""

    def __init__(self, last_done: str | None) -> None:
        self._conn = sqlite3.connect(":memory:")
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(
            "CREATE TABLE chores (id, title, description, assignee, recurrence_type,"
            " recurrence_rule, shame_after_days, active, created_at, due_date, object, qualifier);"
            "CREATE TABLE chore_completions"
            " (id INTEGER PRIMARY KEY, chore_id, completed_at, completed_by, completed_via);"
            "INSERT INTO chores VALUES ('dog', 'Dog', NULL, 'primary', 'schedule',"
            """ '{"frequency": "DAILY", "interval": 2}', 3, 1, '2026-05-01 12:00:00',"""
            " NULL, NULL, NULL);"
        )
        if last_done:
            self._conn.execute(
                "INSERT INTO chore_completions VALUES (1, 'dog', ?, 'primary', 'email')",
                (last_done,),
            )

    async def fetch_all(self, sql: str, params: tuple = ()) -> list[dict[str, Any]]:
        return [dict(r) for r in self._conn.execute(sql, params)]

    async def fetch_one(self, sql: str, params: tuple = ()) -> dict[str, Any] | None:
        rows = await self.fetch_all(sql, params)
        return rows[0] if rows else None


async def _overdue(last_done: str | None, now: datetime) -> int:
    [status] = await ChoreStore(_Db(last_done)).status_for_all_active(now, TZ)  # type: ignore[arg-type]
    return status.overdue_days


async def test_skipping_an_every_2_days_chore_makes_it_overdue() -> None:
    now = datetime(2026, 5, 30, 18, tzinfo=TZ)
    assert await _overdue("2026-05-21 15:00:00", now) == 7


async def test_done_today_is_not_due_today() -> None:
    # 03:00 UTC on the 31st is still the evening of the 30th in Denver.
    assert await _overdue("2026-05-31 03:00:00", datetime(2026, 5, 30, 22, tzinfo=TZ)) == -2
