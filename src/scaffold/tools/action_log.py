"""A record of what an agent's tools did, kept by code instead of by the model."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Any

import structlog

if TYPE_CHECKING:
    from scaffold.storage.database import Database

log = structlog.get_logger()

_KEEP = "-30 days"


class ActionKind(StrEnum):
    LOOKUP = "lookup"
    CHANGE = "change"


class ActionStatus(StrEnum):
    STARTED = "started"  # still this at the end of a turn means it never finished
    DONE = "done"
    WAITING = "waiting"  # needs the user's yes
    REFUSED = "refused"  # code didn't allow it
    FAILED = "failed"
    CORRECTED = "corrected"  # the model called it wrongly and was told to fix the call
    REPEATED = "repeated"  # the same call again, not run


# Nothing happened, and there is nothing in it for the user.
_INTERNAL = frozenset({ActionStatus.CORRECTED, ActionStatus.REPEATED})
NOT_DONE = frozenset({ActionStatus.FAILED, ActionStatus.REFUSED, ActionStatus.STARTED})


@dataclass(frozen=True)
class ToolReport:
    """What every logged tool returns."""

    summary: str  # one plain sentence the user could read
    data: Any = None  # extra detail for the model
    status: ActionStatus = ActionStatus.DONE


@dataclass
class Action:
    number: int
    tool: str
    kind: ActionKind
    arguments: dict[str, Any]
    status: ActionStatus = ActionStatus.STARTED
    summary: str = ""
    row_id: int = 0
    started: float = field(default_factory=time.monotonic)

    @property
    def worth_telling(self) -> bool:
        """Changes, and lookups that failed."""
        if self.status in _INTERNAL:
            return False
        return self.kind is ActionKind.CHANGE or self.status in NOT_DONE


class ActionLog:
    """The actions of one turn. Written to the database as they happen."""

    def __init__(
        self, db: Database, agent: str, request_id: str = "", conversation_id: str = ""
    ) -> None:
        self._db = db
        self._agent = agent
        self._request_id = request_id
        self._conversation_id = conversation_id
        self.actions: list[Action] = []

    async def delete_old(self) -> None:
        await self._db.execute(
            "DELETE FROM agent_actions WHERE started_at < datetime('now', ?)", (_KEEP,)
        )

    async def start(self, tool: str, kind: ActionKind, arguments: dict[str, Any]) -> Action:
        action = Action(len(self.actions) + 1, tool, kind, arguments)
        self.actions.append(action)
        action.row_id = await self._insert(tool, kind, arguments, action.status)
        return action

    async def _insert(
        self, tool: str, kind: ActionKind, arguments: Any, status: ActionStatus
    ) -> int:
        cursor = await self._db.execute(
            "INSERT INTO agent_actions "
            "(agent, request_id, conversation_id, tool, kind, arguments, status) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (self._agent, self._request_id, self._conversation_id, tool, kind.value,
             json.dumps(arguments, default=str), status.value),
        )  # fmt: skip
        return cursor.lastrowid or 0

    async def note(self, step: str, details: Any) -> None:
        """Keep something the agent decided, next to its actions. For debugging only."""
        await self._insert(step, ActionKind.LOOKUP, details, ActionStatus.DONE)

    async def finish(self, action: Action, status: ActionStatus, summary: str) -> None:
        action.status, action.summary = status, summary
        duration_ms = int((time.monotonic() - action.started) * 1000)
        await self._db.execute(
            "UPDATE agent_actions SET status = ?, summary = ?, duration_ms = ? WHERE id = ?",
            (status.value, summary, duration_ms, action.row_id),
        )
        # No arguments or summary: they can quote the user.
        log.info(
            "agent_action", agent=self._agent, tool=action.tool, status=status.value,
            request_id=self._request_id[:8], duration_ms=duration_ms,
        )  # fmt: skip

    def worth_telling(self) -> list[Action]:
        return [a for a in self.actions if a.worth_telling]

    def done(self) -> set[str]:
        """Names of the tools that finished their job this turn."""
        return {a.tool for a in self.actions if a.status is ActionStatus.DONE}
