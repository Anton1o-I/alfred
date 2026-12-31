"""Workflow steps for action=complete: record it, then write a line of praise."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import structlog

from alfred.agents.tasks.outcomes import Outcome
from alfred.agents.tasks.state import TasksState
from alfred.agents.tasks.targets import matched_id, tracked_chore
from alfred.specialists.celebrate.specialist import CompletionCheerInput, generate_cheer

if TYPE_CHECKING:
    from alfred.agents.tasks.store import ChoreStore
    from scaffold.routing.clients import LiteLLMClient

log = structlog.get_logger()


@dataclass(frozen=True)
class CompleteSteps:
    store: ChoreStore
    client: LiteLLMClient

    async def write(self, state: TasksState) -> dict[str, Any]:
        chore_id = matched_id(state)
        if not chore_id:
            return {"outcome": Outcome.TARGET_NOT_FOUND.value}
        chore = tracked_chore(state, chore_id)
        try:
            completion = await self.store.record_completion(
                chore_id=chore_id,
                completed_by=chore.get("assignee") or "household",
                completed_via="email",
            )
        except Exception as e:  # noqa: BLE001
            log.error("tasks_complete_failed", error=str(e))
            return {"outcome": Outcome.ERROR.value, "error_message": str(e)}
        return {
            "completed_chore": {
                "id": chore_id,
                "title": chore.get("title", chore_id),
                "completed_by": completion.completed_by,
                "completed_at": completion.completed_at,
            },
            "outcome": Outcome.COMPLETED.value,
        }

    async def cheer(self, state: TasksState) -> dict[str, Any]:
        """Never fails. Without a line, the reply uses its plain "Chore completed" header."""
        done = state.get("completed_chore") or {}
        if not done.get("title") or not done.get("id"):
            return {"cheer_line": ""}
        item = CompletionCheerInput(
            chore_id=str(done["id"]),
            title=str(done["title"]),
            assignee=str(done.get("completed_by") or "household"),
        )
        try:
            return {"cheer_line": await generate_cheer(item, self.client)}
        except Exception as e:  # noqa: BLE001
            log.warning("tasks_completion_cheer_failed", error=str(e), chore_id=item.chore_id)
            return {"cheer_line": ""}
