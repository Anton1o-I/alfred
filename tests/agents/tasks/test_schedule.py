"""When chores come due. 2026-06-02 is a Tuesday."""

from __future__ import annotations

from datetime import date
from typing import Any

import pytest

from alfred.agents.tasks.schedule import is_frequent, next_due_date

ADDED = date(2026, 5, 1)  # a Friday


def _rule(frequency: str, interval: int = 1, *byday: str) -> dict[str, Any]:
    return {"frequency": frequency, "interval": interval, "byday": list(byday)}


def _day(iso: str) -> date:
    return date.fromisoformat(iso)


@pytest.mark.parametrize(
    ("rule", "last_done", "due"),
    [
        (_rule("DAILY"), "2026-06-02", "2026-06-03"),
        (_rule("DAILY", 2), "2026-05-21", "2026-05-23"),
        (_rule("WEEKLY"), "2026-06-02", "2026-06-09"),
        (_rule("WEEKLY", 3), "2026-06-02", "2026-06-23"),
        (_rule("MONTHLY"), "2026-01-31", "2026-02-28"),
        (_rule("MONTHLY", 6), "2026-09-15", "2027-03-15"),
        (_rule("YEARLY"), "2024-02-29", "2025-02-28"),
        ({}, "2026-06-02", "2026-06-03"),
    ],
)
def test_intervals_count_from_the_last_time(rule: dict, last_done: str, due: str) -> None:
    assert next_due_date(rule, _day(last_done), ADDED) == _day(due)


@pytest.mark.parametrize(
    ("rule", "due"),
    [
        (_rule("DAILY"), "2026-05-02"),
        (_rule("MONTHLY"), "2026-06-01"),
        (_rule("WEEKLY", 1, "TU"), "2026-05-05"),
        (_rule("WEEKLY", 1, "FR"), "2026-05-01"),
    ],
)
def test_never_done_counts_from_when_it_was_added(rule: dict, due: str) -> None:
    assert next_due_date(rule, None, ADDED) == _day(due)


@pytest.mark.parametrize(
    ("rule", "last_done", "due"),
    [
        (_rule("WEEKLY", 1, "TU"), "2026-06-02", "2026-06-09"),  # on the day
        (_rule("WEEKLY", 1, "TU"), "2026-06-01", "2026-06-09"),  # the day before
        (_rule("WEEKLY", 1, "TU"), "2026-06-04", "2026-06-09"),  # two days late
        (_rule("WEEKLY", 1, "TU", "FR"), "2026-06-02", "2026-06-05"),
        (_rule("WEEKLY", 1, "TU", "FR"), "2026-06-05", "2026-06-09"),
        (_rule("WEEKLY", 1, "MO", "TU"), "2026-06-01", "2026-06-02"),  # Monday isn't Tuesday early
        (_rule("WEEKLY", 2, "SA"), "2026-06-06", "2026-06-20"),
        (_rule("WEEKLY", 2, "SA"), "2026-06-05", "2026-06-20"),
        (_rule("DAILY", 1, "MO", "TU", "WE", "TH", "FR"), "2026-06-05", "2026-06-08"),
    ],
)
def test_weekday_chores_stay_on_their_days(rule: dict, last_done: str, due: str) -> None:
    assert next_due_date(rule, _day(last_done), ADDED) == _day(due)


@pytest.mark.parametrize(
    ("rule", "expected"),
    [
        (_rule("DAILY"), True),
        (_rule("DAILY", 2), True),
        (_rule("DAILY", 3), False),
        (_rule("WEEKLY", 1, "MO", "TU", "WE", "TH", "FR"), True),
        (_rule("WEEKLY", 1, "TU", "FR"), False),
        (_rule("WEEKLY"), False),
        (_rule("MONTHLY"), False),
        ({}, False),
    ],
)
def test_is_frequent(rule: dict, expected: bool) -> None:
    assert is_frequent(rule) is expected
