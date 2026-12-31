"""What each tasks step decides, without a model or a database."""

from __future__ import annotations

from typing import Any

import pytest

from alfred.agents.tasks.create import CreateSteps
from alfred.agents.tasks.outcomes import Outcome
from alfred.agents.tasks.targets import TargetSteps
from alfred.agents.tasks.update import UpdateSteps
from alfred.agents.tasks.workflow import route_after_intent

CHORES = [
    {"id": "trash", "title": "Take out trash", "object": "trash", "qualifier": None},
    {"id": "main-bath", "title": "Clean main bathroom", "object": "bathroom", "qualifier": "main"},
]


def _create() -> CreateSteps:
    # No store or models: any step that reached for one would fail.
    return CreateSteps(store=None, parser=None, dedup=None, names={})  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("shape", "confidence", "chore_id"),
    [
        ({"object": "Trash"}, "high", "trash"),
        ({"object": "bathroom"}, "medium", "main-bath"),
        ({"object": "bathroom", "qualifier": "kids"}, "none", None),
        ({"object": "lawn"}, "none", None),
    ],
)
async def test_duplicates_are_judged_by_what_the_chore_acts_on(
    shape: dict[str, str], confidence: str, chore_id: str | None
) -> None:
    state = {"parsed_chore": {"title": "X", **shape}, "active_chores": CHORES}
    check = (await _create().check_duplicates(state))["duplicate_check"]
    assert (check["confidence"], check["existing_chore_id"]) == (confidence, chore_id)


@pytest.mark.parametrize(
    ("draft", "result"),
    [
        ({"title": "Call", "due_date_iso": "2026-05-22"}, "once"),
        ({"title": "Mop", "recurrence": {"frequency": "WEEKLY"}}, "schedule"),
        ({"title": "Mop"}, Outcome.INCOMPLETE),
        ({"recurrence": {"frequency": "WEEKLY"}}, Outcome.INCOMPLETE),
        ({"title": "Call", "recurrence_type": "once"}, Outcome.INCOMPLETE),
    ],
)
async def test_validate_fills_in_the_type_or_says_what_is_missing(
    draft: dict[str, Any], result: str
) -> None:
    updates = await _create().validate({"parsed_chore": draft})
    if result == Outcome.INCOMPLETE:
        assert updates["outcome"] == Outcome.INCOMPLETE
        assert updates["completeness_issues"]
    else:
        assert updates["parsed_chore"]["recurrence_type"] == result


async def test_an_exact_id_is_matched_without_the_model() -> None:
    steps = TargetSteps(parser=None, matcher=None)  # type: ignore[arg-type]
    state = {"active_chores": CHORES, "target_reference": {"reference": " Trash "}}
    match = (await steps.match(state))["target_match"]
    assert (match["confidence"], match["chore_id"]) == ("high", "trash")


@pytest.mark.parametrize(
    ("action", "confidence", "step"),
    [
        ("complete", "high", "write_completion"),
        ("delete", "high", "soft_delete_chore_action"),
        ("update", "high", "apply_chore_update"),
        ("delete", "medium", "mark_target_needs_confirmation"),
        ("delete", "none", "mark_target_not_found"),
        ("list", "high", "mark_clarification"),
    ],
)
def test_only_a_sure_match_changes_a_chore(action: str, confidence: str, step: str) -> None:
    state = {"action": action, "target_match": {"confidence": confidence}}
    assert TargetSteps.after_match(state) == step


def test_nothing_is_written_without_a_target_or_a_change() -> None:
    assert UpdateSteps.after_parse({"outcome": Outcome.TARGET_NOT_FOUND}) == "build_reply"
    assert UpdateSteps.after_parse({}) == "reason_about_target_match"
    assert route_after_intent({}) == "mark_clarification"
