"""When a chore is next due. Plain dates in, plain date out: no database, no clock.

A missed chore stays due from the first date it was missed, so the days since
then are how overdue it is.
"""

from __future__ import annotations

from calendar import monthrange
from datetime import date, timedelta
from typing import Any

_WEEKDAYS = {"MO": 0, "TU": 1, "WE": 2, "TH": 3, "FR": 4, "SA": 5, "SU": 6}
_ONE_DAY = timedelta(days=1)


# Chores due at least this often are shamed sooner: a missed day matters more.
_FREQUENT_GAP_DAYS = 2


def is_frequent(rule: dict[str, Any]) -> bool:
    """True for chores due every day or two, or on at least four days a week."""
    frequency = (rule.get("frequency") or "").upper()
    interval = max(1, int(rule.get("interval") or 1))
    days = _weekdays(rule)
    if days and frequency in {"DAILY", "WEEKLY"}:
        return interval == 1 and 7 / len(days) <= _FREQUENT_GAP_DAYS
    return frequency == "DAILY" and interval <= _FREQUENT_GAP_DAYS


def next_due_date(rule: dict[str, Any], last_done: date | None, added: date) -> date:
    """The first date a repeating chore is due after it was last done.

    Chores tied to weekdays stay on those weekdays. Everything else counts
    from the last time it was done, or from when it was added.
    """
    frequency = (rule.get("frequency") or "DAILY").upper()
    interval = max(1, int(rule.get("interval") or 1))
    days = _weekdays(rule)
    if days and frequency in {"DAILY", "WEEKLY"}:
        weeks = interval if frequency == "WEEKLY" else 1
        return _next_weekday(days, weeks, last_done, added)
    return _add_interval(last_done or added, frequency, interval)


def _weekdays(rule: dict[str, Any]) -> set[int]:
    return {_WEEKDAYS[d.upper()] for d in rule.get("byday") or [] if d.upper() in _WEEKDAYS}


def _next_weekday(days: set[int], weeks: int, last_done: date | None, added: date) -> date:
    if last_done is None:
        return _first_match(days, added, step=_ONE_DAY)
    covered = _occurrence_covered(days, last_done)
    week_start = covered - timedelta(days=covered.weekday())
    later_this_week = [d for d in sorted(days) if d > covered.weekday()]
    if later_this_week:
        return week_start + timedelta(days=later_this_week[0])
    return week_start + timedelta(weeks=weeks, days=min(days))


def _occurrence_covered(days: set[int], done: date) -> date:
    """Which scheduled date this counts for: that day, the next day, or the last one missed."""
    if done.weekday() not in days and (done + _ONE_DAY).weekday() in days:
        return done + _ONE_DAY
    return _first_match(days, done, step=-_ONE_DAY)


def _first_match(days: set[int], start: date, step: timedelta) -> date:
    day = start
    while day.weekday() not in days:
        day += step
    return day


def _add_interval(start: date, frequency: str, interval: int) -> date:
    if frequency == "WEEKLY":
        return start + timedelta(weeks=interval)
    if frequency == "MONTHLY":
        return _add_months(start, interval)
    if frequency == "YEARLY":
        return _add_months(start, 12 * interval)
    return start + timedelta(days=interval)


def _add_months(start: date, months: int) -> date:
    """Same day of the month, or the last day when that month is shorter."""
    years, month = divmod(start.month - 1 + months, 12)
    year = start.year + years
    return date(year, month + 1, min(start.day, monthrange(year, month + 1)[1]))
