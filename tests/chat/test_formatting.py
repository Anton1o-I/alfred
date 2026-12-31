from __future__ import annotations

from alfred.chat.formatting import for_chat


def test_email_layout_becomes_labelled_lines() -> None:
    reply = (
        "Chore added\n──────────────\n\nDust shelves\n\n"
        "  Assignee    Household\n  Schedule    weekly on FR (schedule-based)\n"
    )
    assert for_chat(reply) == (
        "Chore added\n\nDust shelves\n\n"
        "Assignee: Household\nSchedule: weekly on FR (schedule-based)"
    )


def test_bullets_and_prose_are_left_alone() -> None:
    reply = "UPCOMING\n  • Dust shelves (Household) — due 2027-01-05\n\nReply 'add anyway' if so."
    assert for_chat(reply) == reply
