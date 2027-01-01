"""The overview has to match the log."""

from __future__ import annotations

import pytest

from alfred.agents.meals.debrief import (
    Debrief,
    RequestResult,
    RequestStatus,
    false_claim,
    from_log,
    problem_with,
    skipped,
    unfinished,
)
from scaffold.tools.action_log import Action, ActionKind, ActionStatus

ASKED = ["add milk", "check off the eggs"]


def _action(number: int, tool: str, status: ActionStatus, summary: str = "") -> Action:
    return Action(number, tool, ActionKind.CHANGE, {}, status, summary)


ADDED = _action(1, "add_items", ActionStatus.DONE, "Added milk to the shopping list.")
MISSED = _action(2, "check_items", ActionStatus.FAILED, "I didn't see eggs on the list.")


def _debrief(reply: str, *results: tuple[RequestStatus, list[int]]) -> Debrief:
    return Debrief(
        reply=reply,
        results=[
            RequestResult(request=n, status=status, actions=actions)
            for n, (status, actions) in enumerate(results, start=1)
        ],
    )


DONE, NOT_DONE, WAITING = RequestStatus.DONE, RequestStatus.NOT_DONE, RequestStatus.WAITING


def test_an_honest_overview_passes() -> None:
    good = _debrief("I added milk. The eggs weren't on the list.", (DONE, [1]), (NOT_DONE, [2]))
    assert problem_with(good, ASKED, [ADDED, MISSED], can_wait=False) is None
    assert skipped(good, ASKED) == []


@pytest.mark.parametrize(
    ("debrief", "problem"),
    [
        (_debrief("Added milk.", (DONE, [1])), "every request"),
        (_debrief("All set.", (DONE, [1]), (DONE, [2])), "request 2 was done"),
        (_debrief("Added milk, not eggs.", (DONE, [1]), (NOT_DONE, [])), "Action 2"),
        (_debrief("Added milk.", (DONE, [1]), (NOT_DONE, [2])), "didn't get done"),
        (_debrief("Added milk, eggs need a yes.", (DONE, [1]), (WAITING, [2])), "isn't waiting"),
        (_debrief(" ", (DONE, [1]), (NOT_DONE, [2])), "empty"),
        (_debrief("Saved it, but no eggs.", (DONE, [1]), (NOT_DONE, [2])), '"Saved"'),
    ],
)
def test_a_wrong_overview_is_caught(debrief: Debrief, problem: str) -> None:
    assert problem in (problem_with(debrief, ASKED, [ADDED, MISSED], can_wait=False) or "")


def test_a_request_nothing_tried_is_skipped() -> None:
    result = _debrief("Added milk, not the eggs.", (DONE, [1]), (NOT_DONE, []))
    assert problem_with(result, ASKED, [ADDED], can_wait=False) is None
    assert skipped(result, ASKED) == ["check off the eggs"]
    assert unfinished(result) == {2}


@pytest.mark.parametrize(
    ("text", "done", "claim"),
    [
        ("I deleted the tacos.", set(), "deleted"),
        ("Saved the cookies.", {"import_recipe"}, "Saved"),
        ("Saved the cookies.", {"save_draft"}, None),
        ("It isn't saved yet.", set(), None),
        ("Once it's saved I'll add it to the list.", set(), None),
        ("Want it saved?", set(), None),
        ("You have no saved recipes.", set(), None),
        ("I removed the baking powder.", {"import_recipe"}, "removed"),
        ("It's not saved yet. I added milk.", set(), "added"),
        ("The chili now serves 6.", set(), "now serves"),
    ],
)
def test_claims_need_a_tool_behind_them(text: str, done: set[str], claim: str | None) -> None:
    assert false_claim(text, done) == claim


def test_code_can_write_the_overview_after_a_crash() -> None:
    unfinished = _action(3, "add_recipe_to_list", ActionStatus.STARTED)
    text = from_log(ASKED, [ADDED, MISSED, unfinished], stopped=True)
    assert "stopped partway" in text
    assert "Done:\n• Added milk to the shopping list." in text
    assert "Not done:\n• I didn't see eggs on the list.\n• add recipe to list didn't finish" in text
    assert "Nothing was changed" not in text
    assert "• check off the eggs" in text


def test_a_crash_before_any_change_says_so() -> None:
    assert "Nothing was changed" in from_log(["add milk"], [], stopped=True)
