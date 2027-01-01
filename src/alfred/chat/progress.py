"""User-facing wording for orchestrator progress events.

Only steps worth telling a person about are listed. Anything missing maps to
None and the chat keeps showing the previous status.
"""

from __future__ import annotations

from scaffold.orchestrator.progress import ProgressEvent

_ROUTER_STEPS: dict[str, str] = {
    "classify_intent": "Reading your message…",
}

_AGENT_START: dict[str, str] = {
    "calendar": "Opening the calendar…",
    "tasks": "Opening the chore list…",
    "meals": "Opening the recipe book…",
    "curator": "Putting together the reading list…",
}

AGENT_STEPS: dict[str, dict[str, str]] = {
    "calendar": {
        "parse_event": "Working out the event details…",
        "check_conflicts": "Checking for conflicts…",
        "create_event": "Adding it to the calendar…",
        "parse_delete_target": "Working out which event you mean…",
        "fetch_candidates_for_delete": "Looking through the calendar…",
        "delete_event_action": "Removing the event…",
        "parse_update_target": "Working out which event you mean…",
        "fetch_candidates_for_update": "Looking through the calendar…",
        "update_event_action": "Updating the event…",
        "parse_question": "Working out which days you mean…",
        "answer_question": "Looking through the calendar…",
    },
    "tasks": {
        "parse_chore_draft": "Working out the chore details…",
        "check_for_duplicates": "Checking for duplicates…",
        "write_chore": "Adding the chore…",
        "parse_target_reference": "Working out which chore you mean…",
        "parse_chore_update": "Working out what to change…",
        "write_completion": "Marking it done…",
        "soft_delete_chore_action": "Removing the chore…",
        "apply_chore_update": "Updating the chore…",
        "render_pending_summary": "Looking through the chores…",
    },
    "meals": {
        "read_requests": "Working out what you asked for…",
        "work": "Working on it…",
        "debrief": "Checking what got done…",
    },
}

_EXECUTE_NODE = "execute_agent"


def describe(event: ProgressEvent) -> str | None:
    """Return the status line for an event, or None if it isn't worth showing."""
    if event.nested:
        return AGENT_STEPS.get(event.agent, {}).get(event.node)
    if event.node == _EXECUTE_NODE:
        return _AGENT_START.get(event.agent)
    return _ROUTER_STEPS.get(event.node)
