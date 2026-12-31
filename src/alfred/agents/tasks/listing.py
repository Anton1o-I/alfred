"""Workflow step for action=list: open chores, for everyone or for one person."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

import structlog

from alfred.agents.tasks.outcomes import Outcome
from alfred.agents.tasks.state import TasksState

if TYPE_CHECKING:
    from alfred.agents.tasks.store import ChoreStatus, ChoreStore

log = structlog.get_logger()


@dataclass(frozen=True)
class ListSteps:
    store: ChoreStore
    names: Mapping[str, str]
    timezone_name: str
    now: Callable[[], datetime]

    async def summarize(self, state: TasksState) -> dict[str, Any]:
        statuses = await self.store.status_for_all_active(
            now=self.now(), tz=ZoneInfo(self.timezone_name)
        )
        reference = ((state.get("list_target") or {}).get("reference") or "").strip()
        slot = resolve_assignee_filter(reference, self.names)
        label = ""
        if slot is not None:
            statuses = filter_pending_by_assignee(statuses, slot)
            label = _assignee_filter_label(slot, self.names)
            log.info(
                "tasks_list_filtered", reference=reference, filter_slot=slot, kept=len(statuses)
            )
        elif reference:
            log.info("tasks_list_filter_unresolved", reference=reference)
        return {
            "pending_summary": [_summary(s) for s in statuses],
            "list_target_label": label,
            "outcome": Outcome.LISTED.value,
        }


def _summary(status: ChoreStatus) -> dict[str, Any]:
    done = status.last_completed_at
    return {
        "id": status.chore.id,
        "title": status.chore.title,
        "assignee": status.chore.assignee,
        "next_due_iso": status.next_due.isoformat(),
        "overdue_days": status.overdue_days,
        "last_completed_at": done.isoformat() if done else None,
    }


# Household-scope phrases the user might type to mean "filter to household".
# Personal-name matches go through `name_map` (case-insensitive). These never
# resolve to 'primary'/'secondary' — they only target the shared bucket.
_HOUSEHOLD_ALIASES: frozenset[str] = frozenset(
    {"household", "the household", "us", "we", "the family", "family", "everyone"}
)


def resolve_assignee_filter(
    reference: str, name_map: Mapping[str, str]
) -> str | None:
    """Resolve a user phrase to an assignee slot, or None if no match.

    Match order:
      1. Exact slot literals ('primary'/'secondary'/'household').
      2. Household aliases ('us', 'the family', …).
      3. Case-insensitive display-name match from name_map ('Alex' → primary).

    Returns 'primary' / 'secondary' / 'household' / None.
    """
    ref = reference.strip().lower()
    if not ref:
        return None
    if ref in ("primary", "secondary", "household"):
        return ref
    if ref in _HOUSEHOLD_ALIASES:
        return "household"
    for slot, display in name_map.items():
        if display and display.lower() == ref:
            return slot
    # Loose contains for phrasings like "what does Alex owe" if the model
    # echoed the full clause rather than just the name.
    for slot, display in name_map.items():
        if display and display.lower() in ref:
            return slot
    if any(alias in ref for alias in _HOUSEHOLD_ALIASES):
        return "household"
    return None


def _assignee_filter_label(slot: str, name_map: Mapping[str, str]) -> str:
    """Display label for the filtered list header."""
    if slot == "household":
        return "Household"
    return name_map.get(slot) or slot.title()


def filter_pending_by_assignee[T: Any](
    statuses: list[T], filter_slot: str
) -> list[T]:
    """Keep only statuses whose chore.assignee matches the requested slot.

    Personal slots ('primary'/'secondary') match only that exact slot — they
    do NOT include household chores, because the user explicitly asked
    "what does <person> owe". The 'household' filter matches only household
    chores. Tests cover both cases.
    """
    return [s for s in statuses if s.chore.assignee == filter_slot]
