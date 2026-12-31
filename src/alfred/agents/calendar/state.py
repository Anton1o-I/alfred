"""The notes passed from step to step, and the placeholders prompts take from them."""

from __future__ import annotations

from typing import TypedDict

from alfred.agents.calendar.query import CalendarAnswer
from alfred.agents.calendar.schemas import CalendarQuestion

UPCOMING_DAYS = 15


class CalendarState(TypedDict, total=False):
    # Inputs
    email_body: str

    # Date context (enriched up front)
    today_iso: str
    today_day_of_week: str
    timezone_name: str
    upcoming_days: list[dict]

    # Classification
    action: str
    complexity: str  # "simple" → local-default; "complex" → cloud-default

    # Parsed event (for create branch)
    parsed_event: dict
    completeness_issues: list[str]

    # Conflicts
    conflicts: list[dict]

    # Create result
    created_event: dict

    # Delete branch
    delete_target: dict
    matching_events: list[dict]
    match_decision: dict
    deleted_event: dict

    # Update branch
    update_target: dict  # serialized UpdateEventDraft + flat patch fields for replies
    updated_event: dict

    # Query branch
    question: CalendarQuestion
    answer: CalendarAnswer

    # Which intent owns the current match-resolution flow ("delete" | "update").
    # Set by the parse step so mark_needs_confirmation / mark_*_not_found can
    # emit the correct outcome string without forking the marker nodes.
    intent_kind: str

    # Final outcome — drives build_reply
    outcome: str  # created | conflict | incomplete | clarification | answered | error
    error_message: str

    # Reply text/html (output of build_reply)
    reply_plain: str
    reply_html: str

    # Usage accumulators
    input_tokens: int
    output_tokens: int


def message_and_dates(state: CalendarState) -> dict[str, str]:
    """The placeholders shared by every prompt that reads dates out of a message."""
    return {
        "today_day_of_week": state["today_day_of_week"],
        "today_iso": state["today_iso"],
        "timezone_name": state["timezone_name"],
        "upcoming_table": "\n".join(
            f"  +{d['offset_days']:>2}d  {d['iso_date']}  {d['day_of_week']}"
            for d in state["upcoming_days"]
        ),
        "email_body": state["email_body"],
    }
