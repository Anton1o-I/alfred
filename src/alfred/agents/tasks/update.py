"""Workflow steps for action=update: read the change, then apply it."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import structlog

from alfred.agents.tasks.formatting import normalize_title
from alfred.agents.tasks.outcomes import Outcome
from alfred.agents.tasks.prompt_parts import format_existing_block, name_mapping_block
from alfred.agents.tasks.state import TasksState
from alfred.agents.tasks.targets import matched_id
from alfred.prompts import load_prompt

if TYPE_CHECKING:
    from collections.abc import Mapping

    from alfred.agents.tasks.schemas import ChoreUpdateDraft
    from alfred.agents.tasks.specialists import Specialist
    from alfred.agents.tasks.store import ChoreStore

log = structlog.get_logger()


@dataclass(frozen=True)
class UpdateSteps:
    store: ChoreStore
    parser: Specialist[ChoreUpdateDraft]
    names: Mapping[str, str]

    async def parse(self, state: TasksState) -> dict[str, Any]:
        existing = state.get("active_chores") or []
        if not existing:
            return {"outcome": Outcome.TARGET_NOT_FOUND.value}
        prompt = load_prompt("tasks.update").fill(
            existing_block=format_existing_block(existing),
            today_day_of_week=state.get("today_day_of_week", ""),
            today_iso=state.get("today_iso", ""),
            timezone_name=state.get("timezone_name", ""),
            name_mapping_block=name_mapping_block(self.names),
            email_body=state["email_body"],
        )
        invocation = await self.parser.invoke(prompt, state)
        draft = invocation.output
        if draft is None:
            return {
                "outcome": Outcome.INCOMPLETE.value,
                "completeness_issues": ["update_parse_failed"],
                **invocation.updates,
            }
        change = draft.model_dump()
        log.info(
            "tasks_update_parsed",
            target=draft.target_reference,
            changes=[k for k, v in change.items() if k != "target_reference" and v is not None],
            model=invocation.model_label,
        )
        return {
            "update_draft": change,
            "target_reference": {"reference": draft.target_reference},
            **invocation.updates,
        }

    async def apply(self, state: TasksState) -> dict[str, Any]:
        chore_id = matched_id(state)
        if not chore_id:
            return {"outcome": Outcome.TARGET_NOT_FOUND.value}
        fields = _build_update_fields(state.get("update_draft") or {})
        if not fields:
            return {
                "outcome": Outcome.INCOMPLETE.value,
                "completeness_issues": ["no changes specified"],
            }
        try:
            updated = await self.store.update_chore(chore_id, **fields)
        except Exception as e:  # noqa: BLE001
            log.error("tasks_update_failed", error=str(e))
            return {"outcome": Outcome.ERROR.value, "error_message": str(e)}
        if updated is None:
            return {"outcome": Outcome.TARGET_NOT_FOUND.value}
        return {
            "updated_chore": {
                "id": updated.id,
                "title": updated.title,
                "assignee": updated.assignee,
                "recurrence_type": updated.recurrence_type,
                "recurrence_rule": updated.recurrence_rule,
                "due_date": updated.due_date,
                "shame_after_days": updated.shame_after_days,
                "changed_fields": list(fields),
            },
            "outcome": Outcome.UPDATED.value,
        }

    @staticmethod
    def after_parse(state: TasksState) -> str:
        stop = (Outcome.INCOMPLETE.value, Outcome.TARGET_NOT_FOUND.value)
        return "build_reply" if state.get("outcome") in stop else "reason_about_target_match"


def _build_update_fields(draft: dict[str, Any]) -> dict[str, Any]:
    """Translate a ChoreUpdateDraft dict into ChoreStore.update_chore kwargs."""
    fields: dict[str, Any] = {}
    if draft.get("new_title"):
        fields["title"] = normalize_title(draft["new_title"])
    if draft.get("new_assignee"):
        fields["assignee"] = draft["new_assignee"]
    if draft.get("new_recurrence_type"):
        fields["recurrence_type"] = draft["new_recurrence_type"]
    if draft.get("new_recurrence"):
        fields["recurrence_rule"] = draft["new_recurrence"]
    if draft.get("new_shame_after_days") is not None:
        fields["shame_after_days"] = draft["new_shame_after_days"]
    return fields
