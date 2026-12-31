"""Calendar questions: dates, reading events, and the reply. No model needed."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from alfred.agents.calendar.query import (
    MAX_DAYS,
    CalendarQueries,
    ChoreDue,
    DateRange,
    describe_answer,
    named_periods,
    read_event,
    resolve_period,
)
from alfred.agents.calendar.schemas import CalendarQuestion, EventMatches
from alfred.chat.formatting import for_chat

TZ = ZoneInfo("America/Chicago")
TODAY = date(2026, 5, 20)  # a Wednesday
NOW = datetime(2026, 5, 20, 12, tzinfo=TZ)


def _event(title: str, start: str, end: str, uid: str | None = None, **more: Any) -> dict:
    return {
        "id": uid or title, "summary": title,
        "start": {"dateTime": start}, "end": {"dateTime": end}, **more,
    }


def _timed(title: str, day: str, start: str = "15:00", end: str = "16:00", **more: Any) -> dict:
    return _event(title, f"{day}T{start}:00-05:00", f"{day}T{end}:00-05:00", **more)


class _Calendar:
    def __init__(self, events: Sequence[dict], error: Exception | None = None) -> None:
        self.events, self.error = events, error
        self.asked: dict[str, Any] = {}

    def list_events(self, **asked: Any) -> list[dict]:
        self.asked = asked
        if self.error:
            raise self.error
        return list(self.events)


class _Agent:
    def __init__(self, output: Any) -> None:
        self.output, self.prompts = output, []

    async def run(self, prompt: str) -> Any:
        self.prompts.append(prompt)
        usage = SimpleNamespace(input_tokens=10, output_tokens=1)
        return SimpleNamespace(output=self.output, usage=lambda: usage)


async def _ask(
    question: CalendarQuestion,
    events: Sequence[dict] = (),
    *,
    picks: Sequence[int] = (),
    chores: Sequence[ChoreDue] | Exception = (),
    error: Exception | None = None,
) -> tuple[str, SimpleNamespace]:
    async def find_chores(_now: datetime) -> Sequence[ChoreDue]:
        if isinstance(chores, Exception):
            raise chores
        return chores

    calendar, matcher = _Calendar(events, error), _Agent(EventMatches(numbers=list(picks)))
    queries = CalendarQueries(calendar, _Agent(question), matcher, find_chores, lambda: NOW)
    state = {"question": question, "today_iso": TODAY.isoformat(), "timezone_name": TZ.key}
    result = await queries.answer(state)
    reply = describe_answer(result["answer"]) if "answer" in result else ""
    return reply, SimpleNamespace(result=result, calendar=calendar, matcher=matcher)


def _question(**given: Any) -> CalendarQuestion:
    return CalendarQuestion(**{"include_chores": False, **given})


def _day(day: date = TODAY, **more: Any) -> CalendarQuestion:
    return _question(start_date=day, end_date=day, **more)


# ── Dates ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("name", "first", "last"),
    [
        ("tomorrow", "2026-05-21", "2026-05-21"),
        ("this week", "2026-05-20", "2026-05-24"),
        ("this weekend", "2026-05-23", "2026-05-24"),
        ("next week", "2026-05-25", "2026-05-31"),
        ("this month", "2026-05-20", "2026-05-31"),
        ("next month", "2026-06-01", "2026-06-30"),
    ],
)
def test_named_periods(name: str, first: str, last: str) -> None:
    want = DateRange(date.fromisoformat(first), date.fromisoformat(last))
    assert named_periods(TODAY)[name] == want


def test_named_periods_at_awkward_times() -> None:
    sunday = named_periods(date(2026, 5, 24))
    assert sunday["this weekend"] == DateRange(date(2026, 5, 24), date(2026, 5, 24))
    december = named_periods(date(2026, 12, 31))
    assert december["next month"] == DateRange(date(2027, 1, 1), date(2027, 1, 31))


@pytest.mark.parametrize(
    ("question", "first", "last"),
    [
        (_question(), TODAY, date(2026, 5, 26)),
        (_question(looking_for="dentist"), TODAY, date(2026, 8, 17)),
        (_question(start_date=date(2026, 6, 1)), date(2026, 6, 1), date(2026, 6, 1)),
        (_question(end_date=date(2026, 5, 22)), TODAY, date(2026, 5, 22)),
        (
            _question(start_date=date(2026, 5, 22), end_date=TODAY),
            TODAY, date(2026, 5, 22),
        ),
    ],
)
def test_resolve_period(question: CalendarQuestion, first: date, last: date) -> None:
    assert resolve_period(question, TODAY) == DateRange(first, last)


def test_very_long_periods_are_cut_short() -> None:
    period = resolve_period(_question(start_date=TODAY, end_date=date(2030, 1, 1)), TODAY)
    assert (period.last - period.first).days == MAX_DAYS - 1


# ── Reading events ────────────────────────────────────────────────────────


@pytest.mark.parametrize("key", ["dateTime", "date"])  # iCloud and Google
def test_all_day_events_end_on_their_last_day(key: str) -> None:
    raw = {"summary": "Trip", "start": {key: "2026-05-20"}, "end": {key: "2026-05-22"}}
    event = read_event(raw, TZ)
    assert event is not None
    assert (event.start, event.first_day, event.last_day) == (None, TODAY, date(2026, 5, 21))


def test_all_day_event_without_an_end_lasts_one_day() -> None:
    event = read_event({"start": {"dateTime": "2026-05-20"}, "end": {"dateTime": None}}, TZ)
    assert event is not None
    assert event.last_day == TODAY


def test_times_are_shown_in_the_household_zone() -> None:
    event = read_event(_event("x", "2026-05-21T01:00:00+00:00", "2026-05-21T02:00:00+00:00"), TZ)
    assert event is not None
    assert (event.first_day, event.start.hour) == (TODAY, 20)
    floating = read_event(_event("x", "2026-05-20T09:00:00", "2026-05-20T10:00:00"), TZ)
    assert floating is not None
    assert floating.start == datetime(2026, 5, 20, 9, tzinfo=TZ)


def test_ending_at_midnight_stays_on_the_same_day() -> None:
    event = read_event(_event("x", "2026-05-20T22:00:00-05:00", "2026-05-21T00:00:00-05:00"), TZ)
    assert event is not None
    assert event.last_day == TODAY


def test_an_event_with_no_start_is_skipped() -> None:
    assert read_event({"summary": "broken"}, TZ) is None


# ── Answers ───────────────────────────────────────────────────────────────


async def test_events_are_grouped_by_day_with_all_day_first() -> None:
    question = _question(start_date=TODAY, end_date=date(2026, 5, 22))
    reply, run = await _ask(question, [
        _timed("Piano", "2026-05-22"),
        _timed("Dentist", "2026-05-20", location="Main St"),
        _event("Holiday", "2026-05-20", "2026-05-21"),
    ])
    assert reply == (
        "Wednesday, May 20\n"
        "• All day: Holiday\n"
        "• 3:00 pm – 4:00 pm: Dentist (Main St)\n\n"
        "Friday, May 22\n"
        "• 3:00 pm – 4:00 pm: Piano"
    )
    assert for_chat(reply) == reply  # the chat page's tidy-up leaves it alone
    assert run.calendar.asked["time_max"] == datetime(2026, 5, 23, tzinfo=TZ)
    assert run.matcher.prompts == []


async def test_an_overnight_event_shows_on_both_days() -> None:
    question = _question(start_date=TODAY, end_date=date(2026, 5, 21))
    flight = _event("Flight", "2026-05-20T22:00:00-05:00", "2026-05-21T06:00:00-05:00")
    reply, _ = await _ask(question, [flight])
    assert "• From 10:00 pm: Flight" in reply
    assert "• Until 6:00 am: Flight" in reply


async def test_events_outside_the_period_are_dropped() -> None:
    reply, _ = await _ask(_day(), [_event("Holiday", "2026-05-21", "2026-05-22")])
    assert reply == "Nothing on the calendar today."


async def test_empty_days_say_so() -> None:
    assert (await _ask(_day(date(2026, 5, 21))))[0] == "Nothing on the calendar tomorrow."
    reply, _ = await _ask(_question(start_date=TODAY, end_date=date(2026, 5, 24)))
    assert reply == "Nothing on the calendar from Wednesday, May 20 to Sunday, May 24."


async def test_search_shows_only_the_picked_event() -> None:
    events = [_timed("Lunch", "2026-05-21"), _timed("Teeth cleaning", "2026-05-22")]
    reply, run = await _ask(_question(looking_for="dentist"), events, picks=[2, 99, 0])
    assert reply == "Teeth cleaning\n• Friday, May 22, 3:00 pm – 4:00 pm"
    assert run.result["input_tokens"] == 10


async def test_search_counts_a_repeating_event_once() -> None:
    days = ["2026-05-21", "2026-05-28", "2026-06-04", "2026-06-11", "2026-06-18"]
    events = [_timed("Piano", d, uid="piano") for d in days]
    reply, run = await _ask(_question(looking_for="piano"), events, picks=[1])
    assert run.matcher.prompts[0].count("Piano") == 1
    assert reply.count("•") == 3
    assert "…and 2 more by" in reply


async def test_search_with_no_match() -> None:
    reply, _ = await _ask(_question(looking_for="dentist"), [_timed("Lunch", "2026-05-21")])
    assert reply.startswith('I couldn\'t find "dentist" on the calendar')


async def test_chores_appear_with_events_when_asked_for() -> None:
    chores = [
        ChoreDue("Water plants", "Household", TODAY),
        ChoreDue("Mow lawn", "Alex", date(2026, 5, 18)),
        ChoreDue("Clean gutters", "Sam", date(2026, 6, 20)),
    ]
    events = [_timed("Dentist", "2026-05-20")]
    reply, _ = await _ask(_day(include_chores=True), events, chores=chores)
    assert reply.endswith(
        "Chores\n• Mow lawn (Alex), 2 days overdue\n• Water plants (Household), due today"
    )
    assert "Chores" not in (await _ask(_day(), events, chores=chores))[0]


async def test_overdue_chores_stay_off_future_days() -> None:
    late = [ChoreDue("Mow lawn", "Alex", date(2026, 5, 18))]
    reply, _ = await _ask(_day(date(2026, 5, 21), include_chores=True), chores=late)
    assert reply.endswith("No chores due tomorrow.")


async def test_events_survive_a_broken_chore_list() -> None:
    reply, _ = await _ask(
        _day(include_chores=True), [_timed("Dentist", "2026-05-20")], chores=RuntimeError("db")
    )
    assert "Dentist" in reply
    assert "couldn't read the chore list" in reply


async def test_a_calendar_outage_is_not_reported_as_an_empty_day() -> None:
    _, run = await _ask(_day(), error=ConnectionError("secret-host"))
    assert run.result["outcome"] == "error"
    assert "secret-host" not in run.result["error_message"]


async def test_parse_gives_the_model_ready_made_dates() -> None:
    agent = _Agent(_question())
    upcoming = [{"day_of_week": "Friday", "iso_date": "2026-05-22"}]
    await CalendarQueries(_Calendar([]), agent, agent).parse(
        {"today_iso": "2026-05-20", "upcoming_days": upcoming, "email_body": "Any {braces}?"}
    )
    assert "next week: 2026-05-25 to 2026-05-31" in agent.prompts[0]
    assert "Friday: 2026-05-22" in agent.prompts[0]
    assert "Any {braces}?" in agent.prompts[0]
