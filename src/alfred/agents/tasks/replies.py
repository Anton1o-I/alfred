"""Build the user-facing reply for a finished workflow run.

One handler per `Outcome`, registered in a dispatch table. Each handler
inspects the relevant pieces of state and returns a `ReplyPayload` — a
structured record that the rendering layer turns into plain + HTML.

This module owns the user-visible vocabulary: sentences,
and human-friendly wording (display names instead of user_id slots, "every 2
days" instead of the raw RRULE). Replies never show ids, settings the person
didn't ask about, or a model's reasoning.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from typing import Any

from alfred.agents.tasks.formatting import describe_schedule, format_incomplete_text
from alfred.agents.tasks.outcomes import SUCCESS_OUTCOMES, Outcome
from alfred.agents.tasks.renderers import HOUSEHOLD, ReplyPayload

# Assignee slot → fallback label when no display name is configured.
_ASSIGNEE_FALLBACKS: dict[str, str] = {
    "household": "Household",
    "primary": "Primary",
    "secondary": "Secondary",
}

_ADJECTIVES: dict[str, str] = {
    "every day": "daily",
    "every week": "weekly",
    "every month": "monthly",
    "every year": "yearly",
}


def humanize_assignee(assignee: str | None, name_map: dict[str, str]) -> str:
    """Render an assignee slot ('primary'/'secondary'/'household') for users.

    Replaces 'primary'/'secondary' with the configured display name when
    available (e.g. 'Antonio', 'Emily'). 'household' always renders as
    'Household'. Unknown slots are title-cased as a defensive fallback so
    nothing leaks raw enum values.
    """
    if not assignee:
        return "Household"
    if assignee == "household":
        return "Household"
    if assignee in name_map and name_map[assignee]:
        return name_map[assignee]
    return _ASSIGNEE_FALLBACKS.get(assignee, assignee.title())


def _for_whom(chore: dict[str, Any], name_map: dict[str, str]) -> str:
    who = humanize_assignee(chore.get("assignee"), name_map)
    return "the household" if who == _ASSIGNEE_FALLBACKS[HOUSEHOLD] else who


def _describe(chore: dict[str, Any], name_map: dict[str, str]) -> str:
    """One sentence: who a chore is for and when. 'a daily chore for the household'."""
    who = _for_whom(chore, name_map)
    if chore.get("recurrence_type") == "once":
        return f"a one-time chore for {who}, due {_friendly_date(chore.get('due_date'))}"
    rule = chore.get("recurrence_rule") or {}
    adjective = _ADJECTIVES.get(describe_schedule(rule))
    if adjective:
        return f"a {adjective} chore for {who}"
    return f"a chore for {who}, {describe_schedule(rule)}"


def _friendly_date(iso: str | None) -> str:
    try:
        return date.fromisoformat((iso or "")[:10]).strftime("%A, %B %-d")
    except ValueError:
        return "today"


def _title_of(state: dict[str, Any], chore_id: str | None) -> str:
    """A tracked chore's title in quotes, so replies never show its id."""
    for chore in state.get("active_chores") or []:
        if chore["id"] == chore_id:
            return f'"{chore["title"]}"'
    return "one you already have"


# ── Handlers ────────────────────────────────────────────────────────────────
#
# Each takes the full graph state and returns a ReplyPayload. They're tiny
# on purpose — pure functions, no I/O, easy to unit test.


def _reply_created(state: dict[str, Any], name_map: dict[str, str]) -> ReplyPayload:
    c = state["created_chore"]
    return ReplyPayload(body=f'Added "{c["title"]}". It\'s {_describe(c, name_map)}.')


def _reply_completed(state: dict[str, Any], _name_map: dict[str, str]) -> ReplyPayload:
    # The cheer specialist writes a one-line header. It returns an empty
    # string when it fails, and the sentence below stands on its own.
    cheer = (state.get("cheer_line") or "").strip()
    return ReplyPayload(
        header=cheer, body=f'Marked "{state["completed_chore"]["title"]}" as done.'
    )


def _reply_deleted(state: dict[str, Any], _name_map: dict[str, str]) -> ReplyPayload:
    title = state["deleted_chore"]["title"]
    return ReplyPayload(body=f'Removed "{title}". You won\'t get reminders for it anymore.')


def _reply_updated(state: dict[str, Any], name_map: dict[str, str]) -> ReplyPayload:
    c = state["updated_chore"]
    text = f'Updated "{c["title"]}". It\'s now {_describe(c, name_map)}.'
    if "shame_after_days" in (c.get("changed_fields") or []):
        days = c["shame_after_days"]
        text += f" I'll start nagging once it's {days} {'day' if days == 1 else 'days'} overdue."
    return ReplyPayload(body=text)


def _reply_listed(state: dict[str, Any], name_map: dict[str, str]) -> ReplyPayload:
    summary = state.get("pending_summary") or []
    scope_label = (state.get("list_target_label") or "").strip()
    header = f"{scope_label}'s chores" if scope_label else "Your chores"
    if not summary:
        empty_body = (
            f"No pending chores for {scope_label}."
            if scope_label
            else "No chores are currently being tracked."
        )
        return ReplyPayload(header=header, body=empty_body)
    overdue = [s for s in summary if s["overdue_days"] > 0]
    due_today = [s for s in summary if s["overdue_days"] == 0]
    upcoming = [s for s in summary if s["overdue_days"] < 0]
    lines: list[str] = []
    if overdue:
        lines.append("OVERDUE")
        for s in sorted(overdue, key=lambda x: -x["overdue_days"]):
            who = humanize_assignee(s["assignee"], name_map)
            lines.append(f"  • {s['title']} ({who}) — {s['overdue_days']}d overdue")
    if due_today:
        if lines:
            lines.append("")
        lines.append("DUE TODAY")
        for s in due_today:
            who = humanize_assignee(s["assignee"], name_map)
            lines.append(f"  • {s['title']} ({who})")
    if upcoming:
        if lines:
            lines.append("")
        lines.append("UPCOMING")
        for s in upcoming:
            who = humanize_assignee(s["assignee"], name_map)
            lines.append(
                f"  • {s['title']} ({who}) — due {s['next_due_iso'][:10]}"
            )
    return ReplyPayload(header="Your chores", body="\n".join(lines))


def _reply_duplicate_existing(state: dict[str, Any], _name_map: dict[str, str]) -> ReplyPayload:
    existing = _title_of(state, (state.get("duplicate_check") or {}).get("existing_chore_id"))
    return ReplyPayload(
        body=(
            f"That looks the same as {existing}, which is already on the list, so I didn't "
            "add it. Tell me what to change about it, or say 'add anyway' if it's separate."
        )
    )


def _reply_duplicate_needs_confirmation(
    state: dict[str, Any], _name_map: dict[str, str]
) -> ReplyPayload:
    existing = _title_of(state, (state.get("duplicate_check") or {}).get("existing_chore_id"))
    return ReplyPayload(
        body=(
            f"Is that the same as {existing}? Say 'add anyway' if it's a separate chore, "
            "or tell me what to change about the existing one."
        )
    )


def _reply_target_needs_confirmation(
    state: dict[str, Any], _name_map: dict[str, str]
) -> ReplyPayload:
    guess = _title_of(state, (state.get("target_match") or {}).get("chore_id"))
    return ReplyPayload(body=f"Do you mean {guess}? Say 'yes', or tell me which chore it is.")


def _reply_target_not_found(
    state: dict[str, Any], _name_map: dict[str, str]
) -> ReplyPayload:
    ref = (state.get("target_reference") or {}).get("reference") or ""
    tail = f" matching '{ref}'" if ref else ""
    return ReplyPayload(body=f"I couldn't find a chore{tail}. What's it called?")


def _reply_incomplete(state: dict[str, Any], _name_map: dict[str, str]) -> ReplyPayload:
    return ReplyPayload(
        header="Need a bit more info",
        body=format_incomplete_text(state.get("completeness_issues", []) or []),
    )


def _reply_unsupported(state: dict[str, Any], _name_map: dict[str, str]) -> ReplyPayload:
    return ReplyPayload(
        header="Not supported yet",
        body=state.get("error_message", "That action isn't supported yet."),
    )


def _reply_error(_state: dict[str, Any], _name_map: dict[str, str]) -> ReplyPayload:
    # The cause is in the logs; it means nothing to the person asking.
    return ReplyPayload(body="Sorry, something went wrong with that chore. Please try again.")


def _reply_clarification(_state: dict[str, Any], _name_map: dict[str, str]) -> ReplyPayload:
    return ReplyPayload(
        header="Need a bit more info",
        body=(
            "I couldn't tell what you wanted to do with the chore list. Try "
            "something like 'Add chore: take out trash every Tuesday, household'."
        ),
    )


# Dispatch table. New outcomes plug in here without touching the workflow.
_HandlerFn = Callable[[dict[str, Any], dict[str, str]], ReplyPayload]

_HANDLERS: dict[str, _HandlerFn] = {
    Outcome.CREATED.value: _reply_created,
    Outcome.COMPLETED.value: _reply_completed,
    Outcome.DELETED.value: _reply_deleted,
    Outcome.UPDATED.value: _reply_updated,
    Outcome.LISTED.value: _reply_listed,
    Outcome.DUPLICATE_EXISTING.value: _reply_duplicate_existing,
    Outcome.DUPLICATE_NEEDS_CONFIRMATION.value: _reply_duplicate_needs_confirmation,
    Outcome.TARGET_NEEDS_CONFIRMATION.value: _reply_target_needs_confirmation,
    Outcome.TARGET_NOT_FOUND.value: _reply_target_not_found,
    Outcome.INCOMPLETE.value: _reply_incomplete,
    Outcome.UNSUPPORTED.value: _reply_unsupported,
    Outcome.ERROR.value: _reply_error,
    Outcome.CLARIFICATION.value: _reply_clarification,
}


# Maps a populated state-result key to the outcome it implies. Used by
# `resolve_outcome` to defend against state-mismatch UX bugs where a
# side-effect node wrote a chore but `outcome` ended up clobbered or
# empty (see commit history for the reported "Need more info" + chore
# created case).
_RESULT_KEYS: dict[str, Outcome] = {
    "created_chore": Outcome.CREATED,
    "completed_chore": Outcome.COMPLETED,
    "deleted_chore": Outcome.DELETED,
    "updated_chore": Outcome.UPDATED,
}


def resolve_outcome(state: dict[str, Any]) -> tuple[str, str | None]:
    """Pick the outcome to render, falling back to populated-result detection.

    Returns (final_outcome, mismatch_key_or_None). When the state's
    `outcome` doesn't match a populated result dict, we prefer the
    success outcome and return the key name as a signal — callers log a
    warning so the underlying state bug stays visible.
    """
    declared = state.get("outcome") or Outcome.CLARIFICATION.value
    for key, success in _RESULT_KEYS.items():
        if state.get(key) and declared != success.value:
            return success.value, key
    return declared, None


def build_payload(state: dict[str, Any], name_map: dict[str, str]) -> ReplyPayload:
    """Look up the handler for the state's outcome and produce a payload."""
    outcome, _ = resolve_outcome(state)
    handler = _HANDLERS.get(outcome, _reply_clarification)
    return handler(state, name_map)


__all__ = [
    "SUCCESS_OUTCOMES",
    "build_payload",
    "humanize_assignee",
    "resolve_outcome",
]
