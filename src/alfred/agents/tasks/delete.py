"""Workflow step for action=delete: stop tracking a chore. Its history is kept."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import structlog

from alfred.agents.tasks.outcomes import Outcome
from alfred.agents.tasks.state import TasksState
from alfred.agents.tasks.targets import matched_id, tracked_chore

if TYPE_CHECKING:
    from alfred.agents.tasks.store import ChoreStore

log = structlog.get_logger()


@dataclass(frozen=True)
class DeleteSteps:
    store: ChoreStore

    async def remove(self, state: TasksState) -> dict[str, Any]:
        chore_id = matched_id(state)
        if not chore_id:
            return {"outcome": Outcome.TARGET_NOT_FOUND.value}
        try:
            removed = await self.store.soft_delete_chore(chore_id)
        except Exception as e:  # noqa: BLE001
            log.error("tasks_delete_failed", error=str(e))
            return {"outcome": Outcome.ERROR.value, "error_message": str(e)}
        if not removed:
            return {"outcome": Outcome.TARGET_NOT_FOUND.value}
        title = tracked_chore(state, chore_id).get("title", chore_id)
        return {
            "deleted_chore": {"id": chore_id, "title": title},
            "outcome": Outcome.DELETED.value,
        }
