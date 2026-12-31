"""The calendar agent reads real chores through the lookup app.py builds."""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from alfred.agents.calendar.query import ChoreDue
from alfred.agents.tasks.store import ChoreStore
from alfred.app import chore_lookup
from scaffold.storage.database import Database

TZ = ZoneInfo("America/Chicago")


async def test_chore_lookup_reads_the_store_and_uses_display_names(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "t.db"))
    await db.initialize()
    store = ChoreStore(db)
    for chore_id, who in (("mow", "primary"), ("water", "household")):
        await store.add_chore(
            id=chore_id, title=chore_id, assignee=who, recurrence_type="once",
            recurrence_rule={}, due_date="2026-05-20",
        )
    find = chore_lookup(lambda: store, {"primary": "Alex"}, TZ)
    chores = await find(datetime(2026, 5, 20, 12, tzinfo=TZ))
    await db.close()
    due = date(2026, 5, 20)
    assert sorted(chores, key=lambda c: c.title) == [
        ChoreDue("mow", "Alex", due),
        ChoreDue("water", "Household", due),
    ]
