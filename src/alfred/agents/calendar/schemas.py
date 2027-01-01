"""The typed forms the model fills in, one per workflow step that calls it.

Pydantic AI sends each schema with the prompt and checks the reply against it.
The field descriptions reach the model too, so changing one changes behavior.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import AfterValidator, Field

from scaffold.routing.typed_models import ModelReply


def _full_time(value: str) -> str:
    """Add the seconds the model may leave off. Google Calendar requires them."""
    if "T" not in value:
        return value
    try:
        return datetime.fromisoformat(value).isoformat()
    except ValueError:
        return value  # the workflow asks the user about a time it can't read


IsoTime = Annotated[str, AfterValidator(_full_time)]


class IntentClassification(ModelReply):
    """Output of the intent-classifier node."""

    action: Literal["create", "delete", "update", "query", "clarify"] = Field(
        description="What the user wants to do with the calendar."
    )
    reasoning: str = Field(default="", description="One short sentence.")


class RecurrenceRule(ModelReply):
    """How an event repeats. Maps directly onto iCalendar RRULE."""

    frequency: Literal["DAILY", "WEEKLY", "MONTHLY", "YEARLY"] = Field(
        description="How often the event repeats."
    )
    interval: int = Field(default=1, description="Repeat every N (e.g., 2 = every other week).")
    byday: list[str] = Field(
        default_factory=list,
        description=(
            "Days of the week the event runs on for weekly patterns. "
            "Use two-letter codes: MO TU WE TH FR SA SU."
        ),
    )
    until_iso: str | None = Field(
        default=None,
        description="ISO date when the recurrence ends (inclusive). Mutually exclusive with count.",
    )
    count: int | None = Field(
        default=None,
        description="Total number of occurrences. Mutually exclusive with until_iso.",
    )


class EventDraft(ModelReply):
    """Output of the event-parser node."""

    title: str = Field(description="Concise human-readable event name.")
    start_iso: IsoTime | None = Field(
        default=None,
        description=(
            "ISO 8601 with timezone offset. Set whenever the user gives a day, "
            "relative or not, and a clock time. Null if either one is missing."
        ),
    )
    end_iso: IsoTime | None = Field(
        default=None,
        description=(
            "ISO 8601 with timezone offset. Leave null whenever start_iso is "
            "null. When start_iso is set, default to start + 1 hour if the "
            "user gave no explicit end or duration."
        ),
    )
    location: str | None = None
    description: str | None = None
    recurrence: RecurrenceRule | None = Field(
        default=None,
        description=(
            "Set only if the user explicitly asks for a recurring event "
            "('weekly', 'every Tuesday', 'monthly on the 15th', etc.). "
            "Leave null for one-off events."
        ),
    )


class DeleteTarget(ModelReply):
    """Output of the delete-parser node — what event(s) to remove."""

    intent_summary: str = Field(
        description=(
            "Brief restatement of what the user wants to delete, in their own words. "
            "Examples: 'the meeting with Wayne', 'lunch with Sarah', 'the standup'."
        )
    )
    date_hint_iso: str | None = Field(
        default=None,
        description=(
            "ISO date the event is on, if the user specified one (resolve relative "
            "dates using the upcoming-days table). Null if no date hint."
        ),
    )
    time_hint: str | None = Field(
        default=None,
        description="Optional time like '3pm' or 'morning'. Null if unspecified.",
    )


class EventReference(ModelReply):
    """Reference to an existing calendar event — shared by delete and update."""

    intent_summary: str = Field(
        description=(
            "Brief restatement of the target event in the user's own words. "
            "Examples: 'the meeting with Wayne', 'lunch with Sarah', 'my 3pm'."
        )
    )
    date_hint_iso: str | None = Field(
        default=None,
        description=(
            "ISO date the event is on, if the user specified one. Null if no date hint."
        ),
    )
    time_hint: str | None = Field(
        default=None,
        description="Optional time like '3pm' or 'morning'. Null if unspecified.",
    )


class UpdateEventDraft(ModelReply):
    """Output of the update-parser node — what event to modify and how."""

    target: EventReference = Field(
        description="Which existing event the user wants to change."
    )
    new_start_iso: IsoTime | None = Field(
        default=None,
        description=(
            "New start time in ISO 8601 with timezone offset. Set only if the "
            "user explicitly moves/reschedules the event. Null otherwise."
        ),
    )
    new_end_iso: IsoTime | None = Field(
        default=None,
        description=(
            "New end time in ISO 8601 with timezone offset. If the user gives a "
            "new start but no new end, leave null — the action node will keep the "
            "existing duration."
        ),
    )
    new_title: str | None = Field(
        default=None,
        description="New event title, if the user renames it. Null otherwise.",
    )
    new_location: str | None = Field(
        default=None,
        description="New event location, if the user relocates it. Null otherwise.",
    )
    new_notes: str | None = Field(
        default=None,
        description="New free-form notes/description, if the user changes them.",
    )

    def has_any_change(self) -> bool:
        return any(
            v is not None
            for v in (
                self.new_start_iso,
                self.new_end_iso,
                self.new_title,
                self.new_location,
                self.new_notes,
            )
        )


class EventMatchDecision(ModelReply):
    """Output of the match-reasoning node — which event (if any) was matched.

    Shared by delete and update, through `matching.EventMatcher`.
    """

    confidence: Literal["high", "medium", "low", "none"] = Field(
        description=(
            "high: clearly the right event — proceed with delete. "
            "medium: likely match but worth confirming with the user first. "
            "low: weak signal across multiple candidates. "
            "none: no candidate plausibly matches."
        )
    )
    event_id: str | None = Field(
        default=None,
        description="The matched event's id, or null if confidence is 'none'.",
    )
    reasoning: str = Field(
        default="",
        description="One short sentence explaining the match (shown to the user).",
    )


class CalendarQuestion(ModelReply):
    """What the person wants to know."""

    start_date: date | None = Field(
        default=None, description="First day asked about. Null if they gave no dates."
    )
    end_date: date | None = Field(
        default=None, description="Last day asked about, inclusive. Same as start_date for one day."
    )
    looking_for: str | None = Field(
        default=None,
        description=(
            "The particular event they are asking about, such as 'dentist' or 'lunch with Sam'. "
            "Null when they want to see everything in the period."
        ),
    )
    include_chores: bool = Field(
        description=(
            "True if they mention chores, tasks or to-dos, or ask what they have or have to do, "
            "as in 'what do I have today?' or 'what's going on today?'. False if they ask what is "
            "on the calendar or schedule, whether they are free, or about one particular event."
        ),
    )


class EventMatches(ModelReply):
    """Which listed events the question is about."""

    reasoning: str = Field(
        default="", description="One short sentence: which events are the same thing, if any."
    )
    numbers: list[int] = Field(
        default_factory=list, description="Numbers of the matching events. Empty if none match."
    )
