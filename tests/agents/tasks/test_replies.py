"""What people read after changing a chore."""

from __future__ import annotations

from typing import Any

import pytest

from alfred.agents.tasks.renderers import render_reply_html, render_reply_plain
from alfred.agents.tasks.replies import build_payload
from alfred.chat.formatting import for_chat

NAMES = {"primary": "Alex", "secondary": "Sam"}
TRACKED = [{"id": "litter-box-2", "title": "Clean litter box"}]


def _say(**state: Any) -> str:
    return for_chat(render_reply_plain(build_payload({"active_chores": TRACKED, **state}, NAMES)))


def _chore(assignee: str = "household", **fields: Any) -> dict[str, Any]:
    return {
        "id": "litter-box-2",
        "title": "Clean litter box",
        "assignee": assignee,
        "recurrence_type": "schedule",
        "recurrence_rule": {"frequency": "DAILY", "interval": 1, "byday": []},
        "shame_after_days": 3,
        **fields,
    }


@pytest.mark.parametrize(
    ("chore", "sentence"),
    [
        (_chore(), "It's a daily chore for the household."),
        (
            _chore("secondary", recurrence_rule={"frequency": "DAILY", "interval": 2}),
            "It's a chore for Sam, every 2 days.",
        ),
        (
            _chore("primary", recurrence_rule={"frequency": "WEEKLY", "byday": ["TU", "FR"]}),
            "It's a chore for Alex, every Tuesday and Friday.",
        ),
        (
            _chore(recurrence_rule={"frequency": "WEEKLY", "interval": 2, "byday": ["SA"]}),
            "It's a chore for the household, every 2 weeks on Saturday.",
        ),
        (
            _chore("primary", recurrence_type="once", due_date="2026-06-05"),
            "It's a one-time chore for Alex, due Friday, June 5.",
        ),
    ],
)
def test_created_is_one_plain_line(chore: dict[str, Any], sentence: str) -> None:
    assert _say(outcome="created", created_chore=chore) == f'Added "Clean litter box". {sentence}'


def test_updated_mentions_nagging_only_when_that_changed() -> None:
    plain = _say(outcome="updated", updated_chore=_chore(changed_fields=["assignee"]))
    assert plain == 'Updated "Clean litter box". It\'s now a daily chore for the household.'
    nagging = _say(outcome="updated", updated_chore=_chore(changed_fields=["shame_after_days"]))
    assert nagging.endswith("I'll start nagging once it's 3 days overdue.")


REASON = "Both act on object=litter box."
DUPLICATE = {"existing_chore_id": "litter-box-2", "reasoning": REASON}


@pytest.mark.parametrize(
    "state",
    [
        {"outcome": "created", "created_chore": _chore()},
        {"outcome": "updated", "updated_chore": _chore(changed_fields=["title"])},
        {"outcome": "deleted", "deleted_chore": _chore()},
        {"outcome": "completed", "completed_chore": _chore(completed_by="household")},
        {"outcome": "duplicate_existing", "duplicate_check": DUPLICATE},
        {"outcome": "duplicate_needs_confirmation", "duplicate_check": DUPLICATE},
        {
            "outcome": "target_needs_confirmation",
            "target_match": {"chore_id": "litter-box-2", "reasoning": REASON},
        },
    ],
    ids=lambda s: s["outcome"],
)
def test_replies_name_the_chore_and_hide_the_details(state: dict[str, Any]) -> None:
    html = render_reply_html(build_payload({"active_chores": TRACKED, **state}, NAMES))
    for text in (_say(**state), html):
        assert "Clean litter box" in text
        for hidden in ("litter-box-2", REASON, "Shame", "-based", "ID"):
            assert hidden not in text


def test_error_does_not_show_the_cause() -> None:
    assert "sqlite" not in _say(outcome="error", error_message="sqlite3.OperationalError: locked")
