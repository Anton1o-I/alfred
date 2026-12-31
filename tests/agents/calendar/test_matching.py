"""Finding the event a delete or update is about, and what happens next."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import pytest

from alfred.agents.calendar.delete import DeleteSteps
from alfred.agents.calendar.matching import chosen_event, keyword_matches
from alfred.agents.calendar.outcomes import Outcome
from alfred.agents.calendar.update import UpdateSteps, build_patch
from alfred.agents.calendar.workflow import mark_needs_confirmation, route_after_intent

EVENTS: list[dict[str, Any]] = [
    {"id": "a", "summary": "Dentist", "location": "Main St", "description": None},
    {"id": "b", "summary": "Standup", "location": None, "description": "with Wayne"},
]


@pytest.mark.parametrize(
    ("intent_kind", "expected"),
    [
        ("delete", Outcome.DELETE_NEEDS_CONFIRMATION),
        ("update", Outcome.UPDATE_NEEDS_CONFIRMATION),
        (None, Outcome.DELETE_NEEDS_CONFIRMATION),
    ],
)
async def test_confirmation_matches_the_action(intent_kind: str | None, expected: Outcome) -> None:
    state = {"intent_kind": intent_kind} if intent_kind else {}
    assert await mark_needs_confirmation(state) == {"outcome": expected}


@pytest.mark.parametrize(
    ("wanted", "ids"),
    [
        ("the dentist", ["a"]),
        ("meeting with Wayne", ["b"]),
        ("dentist on main", ["a"]),
        ("dentist with Wayne", []),
        ("cancel my meeting tomorrow", []),  # nothing distinctive to go on
    ],
)
def test_keyword_matches(wanted: str, ids: list[str]) -> None:
    assert [e["id"] for e in keyword_matches(wanted, EVENTS)] == ids


def test_an_invented_event_id_is_never_acted_on() -> None:
    state = {"matching_events": EVENTS, "match_decision": {"event_id": "ghost"}}
    assert chosen_event(state) is None


@pytest.mark.parametrize(
    ("confidence", "delete_step", "update_step"),
    [
        ("high", "delete_event_action", "update_event_action"),
        ("medium", "mark_needs_confirmation", "mark_needs_confirmation"),
        ("low", "mark_delete_not_found", "mark_update_not_found"),
        ("none", "mark_delete_not_found", "mark_update_not_found"),
    ],
)
def test_only_a_sure_match_changes_the_calendar(
    confidence: str, delete_step: str, update_step: str
) -> None:
    state = {"match_decision": {"confidence": confidence}}
    assert DeleteSteps.after_match(state) == delete_step
    assert UpdateSteps.after_match(state) == update_step


def test_moving_the_start_keeps_the_length() -> None:
    event = {"start": "2026-05-20T15:00:00-05:00", "end": "2026-05-20T15:45:00-05:00"}
    patch = build_patch({"new_start": "2026-05-20T16:00:00-05:00"}, event)
    assert patch.end == datetime.fromisoformat("2026-05-20T16:45:00-05:00")
    assert build_patch({"new_title": "Checkup"}, event).start is None


def test_an_unknown_action_asks_for_clarification() -> None:
    assert route_after_intent({"action": "query"}) == "parse_question"
    assert route_after_intent({}) == "mark_clarification"
