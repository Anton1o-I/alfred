"""Unit tests for shame-tier resolution and the briefing-split predicate."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest

from alfred.agents.tasks.renderers import (
    TIER_NONE,
    ShameTierTable,
    _should_split_for_shame,
    shame_assignees,
    shame_tier,
)

# Mirrors the production YAML so tier ranges stay realistic in tests.
TIERS: list[dict[str, Any]] = [
    {"tier": 1, "min_days": 3, "frequent_min_days": 1, "row_prefix": "·"},
    {"tier": 2, "min_days": 7, "frequent_min_days": 2, "row_prefix": "!"},
    {"tier": 3, "min_days": 14, "frequent_min_days": 4, "row_prefix": "!!"},
]

WEEKLY = {"frequency": "WEEKLY", "interval": 1}
DAILY = {"frequency": "DAILY", "interval": 1}
EVERY_OTHER_DAY = {"frequency": "DAILY", "interval": 2}


@dataclass
class _FakeChore:
    assignee: str
    title: str = "x"
    shame_after_days: int = 0
    recurrence_type: str = "schedule"
    recurrence_rule: dict[str, Any] = field(default_factory=lambda: dict(WEEKLY))


@dataclass
class _FakeStatus:
    overdue_days: int
    chore: _FakeChore


def _overdue(
    days: int, after: int = 0, assignee: str = "primary", rule: dict[str, Any] = WEEKLY
) -> _FakeStatus:
    return _FakeStatus(days, _FakeChore(assignee, shame_after_days=after, recurrence_rule=rule))


def _table() -> ShameTierTable:
    return ShameTierTable(TIERS)


@pytest.mark.parametrize(
    ("rule", "starts"),
    [(WEEKLY, (3, 7, 14)), (DAILY, (1, 2, 4)), (EVERY_OTHER_DAY, (1, 2, 4))],
    ids=["weekly", "daily", "every-other-day"],
)
def test_frequent_chores_climb_faster(rule: dict[str, Any], starts: tuple[int, ...]) -> None:
    for tier, day in enumerate(starts, start=1):
        assert shame_tier(_overdue(day - 1, rule=rule), table=_table()) == tier - 1
        assert shame_tier(_overdue(day, rule=rule), table=_table()) == tier
    assert shame_tier(_overdue(300, rule=rule), table=_table()) == 3


def test_one_time_chores_use_the_slower_pace() -> None:
    status = _overdue(2, rule=DAILY)
    status.chore.recurrence_type = "once"
    assert shame_tier(status, table=_table()) == TIER_NONE


def test_shame_tier_returns_none_when_no_table() -> None:
    assert shame_tier(_overdue(20), table=None) == TIER_NONE


def test_split_false_when_no_table() -> None:
    statuses = [_FakeStatus(20, _FakeChore("primary"))]
    assert _should_split_for_shame(statuses, None) is False


def test_split_false_when_no_overdue() -> None:
    statuses = [_FakeStatus(-1, _FakeChore("primary"))]
    assert _should_split_for_shame(statuses, _table()) is False


def test_split_false_for_tier_1_only() -> None:
    statuses = [_FakeStatus(3, _FakeChore("primary"))]  # tier 1
    assert _should_split_for_shame(statuses, _table()) is False


def test_split_true_at_tier_2() -> None:
    statuses = [_FakeStatus(8, _FakeChore("primary"))]
    assert _should_split_for_shame(statuses, _table()) is True


def test_split_true_at_tier_3() -> None:
    statuses = [_FakeStatus(30, _FakeChore("primary"))]
    assert _should_split_for_shame(statuses, _table()) is True


def test_split_counts_household_chores() -> None:
    assert _should_split_for_shame([_overdue(8, assignee="household")], _table()) is True


def test_split_mixed_tiers() -> None:
    statuses = [
        _FakeStatus(3, _FakeChore("primary")),       # tier 1
        _FakeStatus(8, _FakeChore("secondary")),     # tier 2 → triggers split
    ]
    assert _should_split_for_shame(statuses, _table()) is True


# ── Each chore's own threshold ──────────────────────────────────────────────


@pytest.mark.parametrize(
    ("overdue_days", "after", "expected"),
    [(1, 1, 1), (9, 10, TIER_NONE), (10, 10, 2), (0, 1, TIER_NONE)],
)
def test_a_chosen_number_decides_when_shaming_starts(
    overdue_days: int, after: int, expected: int
) -> None:
    assert shame_tier(_overdue(overdue_days, after), table=_table()) == expected


def test_an_overdue_household_chore_counts_against_everyone() -> None:
    members = ["primary", "secondary"]
    assert shame_assignees([_overdue(1), _overdue(0, assignee="secondary")], members) == {"primary"}
    assert shame_assignees([_overdue(1, assignee="household")], members) == set(members)
