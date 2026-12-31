"""Answers questions about what's on the calendar.

The local model does two things: it turns the question into dates, and for
"when is the dentist?" it points at matching events. Code fetches the events
and writes the reply, so an answer can't contain an event that isn't there.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

import structlog

from alfred.agents.calendar.outcomes import Outcome
from alfred.agents.calendar.schemas import CalendarQuestion, EventMatches
from alfred.agents.calendar.specialists import add_usage
from alfred.prompts import load_prompt

if TYPE_CHECKING:
    from pydantic_ai import Agent
    from pydantic_ai.usage import RunUsage

log = structlog.get_logger()

DEFAULT_DAYS = 7
SEARCH_DAYS = 90
MAX_DAYS = 92
_MAX_EVENTS = 500  # repeating events count once per occurrence
_TIMES_SHOWN_PER_MATCH = 3


# ── Values the code works with ────────────────────────────────────────────


@dataclass(frozen=True)
class DateRange:
    first: date
    last: date

    def __contains__(self, day: date) -> bool:
        return self.first <= day <= self.last


@dataclass(frozen=True)
class CalendarEvent:
    uid: str
    title: str
    first_day: date
    last_day: date  # inclusive
    start: datetime | None = None  # None for all-day events
    end: datetime | None = None
    location: str | None = None


@dataclass(frozen=True)
class ChoreDue:
    title: str
    assignee: str
    due: date


ChoreLookup = Callable[[datetime], Awaitable[Sequence[ChoreDue]]]


@dataclass(frozen=True)
class CalendarAnswer:
    """Everything the reply needs, and nothing the model wrote."""

    today: date
    period: DateRange
    events: tuple[CalendarEvent, ...] = ()
    looking_for: str | None = None
    chores: tuple[ChoreDue, ...] | None = None  # None when chores weren't asked for
    chores_unavailable: bool = False


# ── Dates ─────────────────────────────────────────────────────────────────


def named_periods(today: date) -> dict[str, DateRange]:
    """Common phrases worked out in code, so the model copies instead of counting."""
    monday = today - timedelta(days=today.weekday())
    sunday = monday + timedelta(days=6)
    month_start = today.replace(day=1)
    next_month = (month_start + timedelta(days=32)).replace(day=1)
    month_after = (next_month + timedelta(days=32)).replace(day=1)
    day, week = timedelta(days=1), timedelta(days=7)
    return {
        "yesterday": DateRange(today - day, today - day),
        "today": DateRange(today, today),
        "tomorrow": DateRange(today + day, today + day),
        "last week": DateRange(monday - week, sunday - week),
        "this week": DateRange(today, sunday),
        "this weekend": DateRange(max(today, sunday - day), sunday),
        "next week": DateRange(monday + week, sunday + week),
        "this month": DateRange(today, next_month - day),
        "next month": DateRange(next_month, month_after - day),
    }


def resolve_period(question: CalendarQuestion, today: date) -> DateRange:
    first, last = question.start_date, question.end_date
    if first is None and last is None:
        days = SEARCH_DAYS if question.looking_for else DEFAULT_DAYS
        return DateRange(today, today + timedelta(days=days - 1))
    first = first or min(today, last or today)
    last = last or first
    if last < first:
        first, last = last, first
    return DateRange(first, min(last, first + timedelta(days=MAX_DAYS - 1)))


# ── Reading events ────────────────────────────────────────────────────────


def _moment(value: dict[str, Any] | None) -> tuple[date | None, datetime | None]:
    """(day, None) for an all-day value, (None, datetime) for a timed one.

    iCloud puts a bare date under `dateTime`. Google uses a separate `date`.
    """
    raw = (value or {}).get("dateTime") or (value or {}).get("date")
    if not raw:
        return None, None
    if "T" not in raw:
        return date.fromisoformat(raw[:10]), None
    return None, datetime.fromisoformat(raw)


def read_event(raw: dict[str, Any], tz: ZoneInfo) -> CalendarEvent | None:
    def local(moment: datetime) -> datetime:
        # A time without a zone means "wherever you are", so take it as ours.
        return moment.replace(tzinfo=tz) if moment.tzinfo is None else moment.astimezone(tz)

    start_day, start = _moment(raw.get("start"))
    end_day, end = _moment(raw.get("end"))
    uid, title = raw.get("id") or "", raw.get("summary") or "Untitled"
    location = raw.get("location")
    if start_day is not None:
        # An all-day event ends on the day after its last day.
        last = max(start_day, (end_day or start_day) - timedelta(days=1))
        return CalendarEvent(uid, title, start_day, last, location=location)
    if start is None:
        return None
    start = local(start)
    end = max(local(end), start) if end else start
    # Ending at midnight doesn't make it an event on the next day.
    last = max(start.date(), (end - timedelta(microseconds=1)).date())
    return CalendarEvent(uid, title, start.date(), last, start, end, location)


def _in_order(event: CalendarEvent) -> tuple[date, bool, str, str]:
    """By day, with all-day events first."""
    begins = event.start.isoformat() if event.start else ""
    return event.first_day, event.start is not None, begins, event.title


def _by_uid(events: Sequence[CalendarEvent]) -> list[list[CalendarEvent]]:
    """Group the occurrences of each repeating event."""
    groups: dict[str, list[CalendarEvent]] = {}
    for i, event in enumerate(events):
        groups.setdefault(event.uid or f"no-uid-{i}", []).append(event)
    return list(groups.values())


def chores_in(chores: Sequence[ChoreDue], period: DateRange, today: date) -> tuple[ChoreDue, ...]:
    """Chores due in the period. Overdue ones count as today's."""
    shown = [
        c for c in chores if c.due in period or (c.due < today and today in period)
    ]
    return tuple(sorted(shown, key=lambda c: (c.due, c.title)))


# ── Writing the reply ─────────────────────────────────────────────────────


def _day(day: date, today: date) -> str:
    year = f", {day.year}" if day.year != today.year else ""
    return f"{day:%A, %B} {day.day}{year}"


def _clock(moment: datetime) -> str:
    return moment.strftime("%-I:%M %p").lower()


def _when(event: CalendarEvent, day: date) -> str:
    """The hours this event covers on one particular day."""
    if event.start is None or event.end is None or event.first_day < day < event.last_day:
        return "All day"
    if event.first_day == event.last_day:
        return _clock(event.start) if event.start == event.end else (
            f"{_clock(event.start)} – {_clock(event.end)}"
        )
    return f"From {_clock(event.start)}" if day == event.first_day else f"Until {_clock(event.end)}"


def _place(event: CalendarEvent) -> str:
    return f" ({event.location})" if event.location else ""


def _period(period: DateRange, today: date) -> str:
    nearby = {today: "today", today + timedelta(days=1): "tomorrow"}
    if period.first == period.last:
        return nearby.get(period.first) or f"on {_day(period.first, today)}"
    return f"from {_day(period.first, today)} to {_day(period.last, today)}"


def _agenda(answer: CalendarAnswer) -> str:
    if not answer.events:
        return f"Nothing on the calendar {_period(answer.period, answer.today)}."
    days: list[str] = []
    day = answer.period.first
    while day <= answer.period.last:
        rows = [
            f"• {_when(e, day)}: {e.title}{_place(e)}"
            for e in answer.events
            if e.first_day <= day <= e.last_day
        ]
        if rows:
            days.append("\n".join([_day(day, answer.today), *rows]))
        day += timedelta(days=1)
    return "\n\n".join(days)


def _found(answer: CalendarAnswer) -> str:
    if not answer.events:
        period = _period(answer.period, answer.today)
        return f'I couldn\'t find "{answer.looking_for}" on the calendar {period}.'
    blocks: list[str] = []
    for occurrences in _by_uid(answer.events):
        shown = occurrences[:_TIMES_SHOWN_PER_MATCH]
        lines = [f"{shown[0].title}{_place(shown[0])}"]
        lines += [f"• {_day(e.first_day, answer.today)}, {_when(e, e.first_day)}" for e in shown]
        if more := len(occurrences) - len(shown):
            lines.append(f"…and {more} more by {_day(answer.period.last, answer.today)}")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def _chores(answer: CalendarAnswer) -> str:
    if answer.chores_unavailable:
        return "I couldn't read the chore list just now."
    if not answer.chores:
        return f"No chores due {_period(answer.period, answer.today)}."
    lines = ["Chores"]
    for chore in answer.chores:
        late = (answer.today - chore.due).days
        if late > 0:
            due = f"{late} day{'s' if late > 1 else ''} overdue"
        else:
            due = "due today" if late == 0 else f"due {_day(chore.due, answer.today)}"
        lines.append(f"• {chore.title} ({chore.assignee}), {due}")
    return "\n".join(lines)


def describe_answer(answer: CalendarAnswer) -> str:
    parts = [_found(answer) if answer.looking_for else _agenda(answer)]
    if answer.chores is not None or answer.chores_unavailable:
        parts.append(_chores(answer))
    return "\n\n".join(parts)


# ── Workflow steps ────────────────────────────────────────────────────────


@dataclass
class CalendarQueries:
    """The two workflow nodes behind action=query."""

    calendar: Any  # CalendarClient or a stand-in with the same list_events
    question_agent: Agent[None, CalendarQuestion]
    match_agent: Agent[None, EventMatches]
    find_chores: ChoreLookup | None = None
    now_fn: Callable[[], datetime] | None = None

    async def parse(self, state: dict[str, Any]) -> dict[str, Any]:
        today = date.fromisoformat(state["today_iso"])
        prompt = load_prompt("calendar.question").fill(
            today=today,
            periods="\n".join(
                f"- {name}: {p.first} to {p.last}" for name, p in named_periods(today).items()
            ),
            days="\n".join(
                f"- {d['day_of_week']}: {d['iso_date']}" for d in state["upcoming_days"]
            ),
            message=state["email_body"],
        )
        result = await self.question_agent.run(prompt)
        question = result.output
        log.info(
            "calendar_question_parsed",
            start=str(question.start_date),
            end=str(question.end_date),
            search=bool(question.looking_for),
            chores=question.include_chores,
        )
        return {"question": question, **add_usage(state, result.usage())}

    async def answer(self, state: dict[str, Any]) -> dict[str, Any]:
        question: CalendarQuestion = state["question"]
        tz = ZoneInfo(state["timezone_name"])
        now = self.now_fn() if self.now_fn else datetime.now(tz)
        today = date.fromisoformat(state["today_iso"])
        period = resolve_period(question, today)
        try:
            events = self._events(period, tz)
        except Exception as e:  # noqa: BLE001 — any calendar failure gets the same reply
            log.error("calendar_query_failed", error_type=type(e).__name__)
            return {
                "outcome": Outcome.ERROR.value,
                "error_message": "I couldn't reach the calendar. Please try again in a minute.",
            }
        updates: dict[str, Any] = {}
        answer = CalendarAnswer(today, period, tuple(events), question.looking_for)
        if question.looking_for and events:
            matches, usage = await self._matching(question.looking_for, events)
            answer = replace(answer, events=tuple(matches))
            updates = add_usage(state, usage)
        if question.include_chores and self.find_chores:
            answer = await self._with_chores(answer, now)
        log.info(
            "calendar_question_answered",
            events=len(answer.events),
            chores=len(answer.chores or ()),
        )
        return {"answer": answer, "outcome": Outcome.ANSWERED.value, **updates}

    def _events(self, period: DateRange, tz: ZoneInfo) -> list[CalendarEvent]:
        raw = self.calendar.list_events(
            time_min=datetime.combine(period.first, time.min, tzinfo=tz),
            time_max=datetime.combine(period.last + timedelta(days=1), time.min, tzinfo=tz),
            max_results=_MAX_EVENTS,
        )
        events = [event for item in raw if (event := read_event(item, tz))]
        # Servers disagree on whether an event touching the edge is inside.
        inside = [e for e in events if e.first_day <= period.last and e.last_day >= period.first]
        return sorted(inside, key=_in_order)

    async def _matching(
        self, looking_for: str, events: Sequence[CalendarEvent]
    ) -> tuple[list[CalendarEvent], RunUsage]:
        groups = _by_uid(events)
        listing = "\n".join(
            f"{n}. {group[0].title}{_place(group[0])}" for n, group in enumerate(groups, start=1)
        )
        result = await self.match_agent.run(
            load_prompt("calendar.search").fill(looking_for=looking_for, events=listing)
        )
        picked = {n for n in result.output.numbers if 1 <= n <= len(groups)}
        return [e for n in sorted(picked) for e in groups[n - 1]], result.usage()

    async def _with_chores(self, answer: CalendarAnswer, now: datetime) -> CalendarAnswer:
        assert self.find_chores is not None
        try:
            chores = await self.find_chores(now)
        except Exception as e:  # noqa: BLE001 — events are still worth showing
            log.warning("calendar_chore_lookup_failed", error_type=type(e).__name__)
            return replace(answer, chores_unavailable=True)
        return replace(answer, chores=chores_in(chores, answer.period, answer.today))

