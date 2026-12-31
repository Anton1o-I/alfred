"""The notes passed from step to step."""

from __future__ import annotations

from typing import TypedDict


class TasksState(TypedDict, total=False):
    """LangGraph state container.

    All keys are optional (`total=False`) — node functions return only
    the slices they touch and LangGraph merges them. Anything not declared
    here is silently dropped by the state machine, so every key a node
    returns MUST appear in this TypedDict.
    """

    # Inputs
    email_body: str

    # Date / chore context (filled by enrich_context)
    today_iso: str
    today_day_of_week: str
    timezone_name: str
    active_chores: list[dict]

    # Classification (filled by classify_intent)
    action: str
    complexity: str

    # Create branch
    parsed_chore: dict
    completeness_issues: list[str]
    duplicate_check: dict
    created_chore: dict

    # Complete / delete / update branches
    target_reference: dict
    target_match: dict
    completed_chore: dict
    deleted_chore: dict
    update_draft: dict
    updated_chore: dict

    # List branch
    pending_summary: list[dict]
    list_target: dict  # {"reference": str} — assignee scope for list action
    list_target_label: str  # humanized scope label, e.g. "Alex" / "Household"

    # Outcome (one of the Outcome enum values)
    outcome: str
    error_message: str

    # Completion-cheer line (filled by generate_completion_cheer; "" on
    # any failure so the renderer falls back to the static banner).
    cheer_line: str

    # Reply text (filled by build_reply)
    reply_plain: str
    reply_html: str

    # Cumulative token usage
    input_tokens: int
    output_tokens: int
