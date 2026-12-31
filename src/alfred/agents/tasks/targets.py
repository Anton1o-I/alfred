"""Finds which chore a complete, delete or update is about. Shared by all three."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import structlog

from alfred.agents.tasks.outcomes import Outcome
from alfred.agents.tasks.prompt_parts import format_existing_block
from alfred.agents.tasks.state import TasksState
from alfred.prompts import load_prompt

if TYPE_CHECKING:
    from alfred.agents.tasks.schemas import TargetMatch, TargetReference
    from alfred.agents.tasks.specialists import Specialist

log = structlog.get_logger()

# The step that makes the change, once we're sure which chore it is.
_ACT = {
    "complete": "write_completion",
    "delete": "soft_delete_chore_action",
    "update": "apply_chore_update",
}


@dataclass(frozen=True)
class TargetSteps:
    parser: Specialist[TargetReference]
    matcher: Specialist[TargetMatch]

    async def parse(self, state: TasksState) -> dict[str, Any]:
        """Restate which chore the message refers to."""
        action = state.get("action", "")
        existing = state.get("active_chores") or []
        nothing = {
            "target_reference": {"reference": ""},
            "outcome": Outcome.TARGET_NOT_FOUND.value,
        }
        if not existing:
            return nothing
        prompt = load_prompt("tasks.target").fill(
            action=action,
            existing_block=format_existing_block(existing),
            email_body=state["email_body"],
        )
        invocation = await self.parser.invoke(prompt, state)
        if invocation.output is None:
            return {
                **nothing,
                "error_message": "target reference parse failed",
                **invocation.updates,
            }
        reference = invocation.output.reference
        log.info(
            "tasks_target_parsed",
            action=action,
            reference=reference,
            model=invocation.model_label,
        )
        return {"target_reference": {"reference": reference}, **invocation.updates}

    async def match(self, state: TasksState) -> dict[str, Any]:
        """Settle on one chore. An exact id wins without asking the model."""
        existing = state.get("active_chores") or []
        if not existing:
            return _match("none", None, "No active chores being tracked.")
        reference = (state.get("target_reference") or {}).get("reference") or ""
        wanted_id = reference.lower().strip()
        if any(c["id"] == wanted_id for c in existing):
            return _match("high", wanted_id, f"Direct id match: '{wanted_id}'.")

        action = state.get("action", "")
        prompt = load_prompt("tasks.match").fill(
            action=action,
            reference=reference or "(no clear reference)",
            email_body=state["email_body"],
            candidates_block="\n".join(
                f"  - id={c['id']}  '{c['title']}'  (assignee={c.get('assignee', '?')})"
                for c in existing
            ),
        )
        invocation = await self.matcher.invoke(prompt, state)
        decision = invocation.output
        if decision is None:
            return {**_match("none", None, "target-match specialist failed"), **invocation.updates}
        log.info(
            "tasks_target_decision",
            action=action,
            confidence=decision.confidence,
            chore_id=decision.chore_id or "",
            model=invocation.model_label,
        )
        return {
            **_match(decision.confidence, decision.chore_id, decision.reasoning),
            **invocation.updates,
        }

    async def ask_to_confirm(self, _state: TasksState) -> dict[str, Any]:
        return {"outcome": Outcome.TARGET_NEEDS_CONFIRMATION.value}

    async def not_found(self, _state: TasksState) -> dict[str, Any]:
        return {"outcome": Outcome.TARGET_NOT_FOUND.value}

    @staticmethod
    def after_parse(state: TasksState) -> str:
        if state.get("outcome") == Outcome.TARGET_NOT_FOUND.value:
            return "build_reply"
        return "reason_about_target_match"

    @staticmethod
    def after_match(state: TasksState) -> str:
        """Act when sure, ask when likely, otherwise say it wasn't found."""
        confidence = (state.get("target_match") or {}).get("confidence", "none")
        unsure = {"medium": "mark_target_needs_confirmation", "none": "mark_target_not_found"}
        if confidence in unsure:
            return unsure[confidence]
        return _ACT.get(state.get("action", ""), "mark_clarification")


def matched_id(state: TasksState) -> str | None:
    return (state.get("target_match") or {}).get("chore_id")


def tracked_chore(state: TasksState, chore_id: str) -> dict[str, Any]:
    """The chore as it was when the message arrived, or {} if the id isn't one of them."""
    return next((c for c in state.get("active_chores") or [] if c["id"] == chore_id), {})


def _match(confidence: str, chore_id: str | None, reasoning: str) -> dict[str, Any]:
    return {
        "target_match": {
            "confidence": confidence,
            "chore_id": chore_id,
            "reasoning": reasoning,
        }
    }
