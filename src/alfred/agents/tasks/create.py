"""Workflow steps for action=create: read the chore, look for a duplicate, save it."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import structlog

from alfred.agents.tasks.formatting import (
    normalize_shape,
    normalize_title,
    shape_reason,
    shape_verdict,
    slugify,
)
from alfred.agents.tasks.outcomes import Outcome
from alfred.agents.tasks.prompt_parts import format_existing_block, name_mapping_block
from alfred.agents.tasks.state import TasksState
from alfred.prompts import load_prompt

if TYPE_CHECKING:
    from collections.abc import Mapping

    from alfred.agents.tasks.schemas import ChoreDraft, DuplicateCheckDecision
    from alfred.agents.tasks.specialists import Specialist
    from alfred.agents.tasks.store import ChoreStore

log = structlog.get_logger()

_DEFAULT_ASSIGNEE = "household"
_DEFAULT_SHAME_DAYS = 3


@dataclass(frozen=True)
class CreateSteps:
    store: ChoreStore
    parser: Specialist[ChoreDraft]
    dedup: Specialist[DuplicateCheckDecision]
    names: Mapping[str, str]

    async def parse(self, state: TasksState) -> dict[str, Any]:
        prompt = load_prompt("tasks.create").fill(
            today_day_of_week=state["today_day_of_week"],
            today_iso=state["today_iso"],
            timezone_name=state["timezone_name"],
            name_mapping_block=name_mapping_block(self.names),
            email_body=state["email_body"],
        )
        invocation = await self.parser.invoke(prompt, state)
        draft = invocation.output
        if draft is None:
            return {**_incomplete(["parse_error"]), **invocation.updates}
        title = normalize_title(draft.title) if draft.title else draft.title
        if title != draft.title:
            log.info("tasks_title_normalized", raw=draft.title, normalized=title)
        log.info(
            "tasks_chore_parsed",
            title=title,
            assignee=draft.assignee,
            recurrence_type=draft.recurrence_type,
            model=invocation.model_label,
        )
        return {"parsed_chore": {**draft.model_dump(), "title": title}, **invocation.updates}

    async def check_duplicates(self, state: TasksState) -> dict[str, Any]:
        """Compare what each chore acts on. Ask the model only if that isn't recorded."""
        draft = state.get("parsed_chore") or {}
        existing = state.get("active_chores") or []
        if not draft.get("title") or not existing:
            return _duplicate("none", None, "")
        has_object = bool(normalize_shape(draft.get("object")))
        if has_object and all(c.get("object") for c in existing):
            return _compare_by_shape(draft, existing)
        # Chores saved before migration 005 have no object.
        log.info(
            "tasks_dedup_llm_fallback",
            reason="missing_shape_on_new_or_existing",
            new_has_object=has_object,
            existing_missing_shape=sum(1 for c in existing if not c.get("object")),
        )
        return await self._ask_model(draft, existing, state)

    async def _ask_model(
        self, draft: dict[str, Any], existing: list[dict], state: TasksState
    ) -> dict[str, Any]:
        prompt = load_prompt("tasks.dedup").fill(
            new_title=draft["title"],
            new_recurrence=_describe_recurrence(draft.get("recurrence") or {}),
            new_assignee=draft.get("assignee") or _DEFAULT_ASSIGNEE,
            existing_block=format_existing_block(existing),
        )
        invocation = await self.dedup.invoke(prompt, state)
        decision = invocation.output
        if decision is None:
            return {**_duplicate("none", None, "dedup specialist failed"), **invocation.updates}
        log.info(
            "tasks_dedup_decision",
            confidence=decision.confidence,
            existing_id=decision.existing_chore_id,
            reasoning=decision.reasoning[:120],
            model=invocation.model_label,
        )
        return {
            **_duplicate(decision.confidence, decision.existing_chore_id, decision.reasoning),
            **invocation.updates,
        }

    async def validate(self, state: TasksState) -> dict[str, Any]:
        """Check the required fields, and work out the recurrence type if it's missing."""
        draft = state.get("parsed_chore") or {}
        issues = [] if draft.get("title") else ["no chore title"]
        due_date = draft.get("due_date_iso")
        rec_type = draft.get("recurrence_type") or ("once" if due_date else "schedule")
        draft["recurrence_type"] = rec_type
        if rec_type == "once":
            if not due_date:
                issues.append(
                    "no due date given for one-time task "
                    "(e.g. 'on Friday', 'tomorrow', '2026-06-01')"
                )
        elif not (draft.get("recurrence") or {}).get("frequency"):
            issues.append("no recurrence given (e.g. 'every Tuesday', 'weekly')")
        return _incomplete(issues) if issues else {"parsed_chore": draft}

    async def write(self, state: TasksState) -> dict[str, Any]:
        draft = state.get("parsed_chore") or {}
        taken = {c["id"] for c in state.get("active_chores") or []}
        rec_type = draft.get("recurrence_type") or "schedule"
        fields = {
            "id": _pick_chore_id(draft.get("id") or slugify(draft["title"]), taken),
            "title": draft["title"],
            "assignee": draft.get("assignee") or _DEFAULT_ASSIGNEE,
            "object": normalize_shape(draft.get("object")),
            "qualifier": normalize_shape(draft.get("qualifier")),
        }
        log.info(
            "tasks_write_chore_start",
            chore_id=fields["id"],
            **{k: v for k, v in fields.items() if k != "id"},
        )
        try:
            chore = await self.store.add_chore(
                **fields,
                description=draft.get("description"),
                recurrence_type=rec_type,
                recurrence_rule=dict(draft.get("recurrence") or {}),
                shame_after_days=draft.get("shame_after_days") or _DEFAULT_SHAME_DAYS,
                due_date=draft.get("due_date_iso") if rec_type == "once" else None,
            )
        except Exception as e:  # noqa: BLE001 — shown to the user as an error
            log.error("tasks_write_failed", error=str(e))
            return {"outcome": Outcome.ERROR.value, "error_message": str(e)}
        log.info("tasks_write_chore_done", chore_id=chore.id)
        return {
            "created_chore": {
                "id": chore.id,
                "title": chore.title,
                "assignee": chore.assignee,
                "recurrence_type": chore.recurrence_type,
                "recurrence_rule": chore.recurrence_rule,
                "shame_after_days": chore.shame_after_days,
                "due_date": chore.due_date,
                "object": chore.object,
                "qualifier": chore.qualifier,
            },
            "outcome": Outcome.CREATED.value,
        }

    async def already_exists(self, _state: TasksState) -> dict[str, Any]:
        return {"outcome": Outcome.DUPLICATE_EXISTING.value}

    async def ask_if_duplicate(self, _state: TasksState) -> dict[str, Any]:
        return {"outcome": Outcome.DUPLICATE_NEEDS_CONFIRMATION.value}

    @staticmethod
    def after_parse(state: TasksState) -> str:
        return "build_reply" if _is_incomplete(state) else "check_for_duplicates"

    @staticmethod
    def after_dedup(state: TasksState) -> str:
        confidence = (state.get("duplicate_check") or {}).get("confidence", "none")
        steps = {"high": "mark_duplicate_high", "medium": "mark_duplicate_medium"}
        return steps.get(confidence, "validate_chore")

    @staticmethod
    def after_validate(state: TasksState) -> str:
        return "build_reply" if _is_incomplete(state) else "write_chore"


def _is_incomplete(state: TasksState) -> bool:
    return state.get("outcome") == Outcome.INCOMPLETE.value


def _incomplete(issues: list[str]) -> dict[str, Any]:
    return {"outcome": Outcome.INCOMPLETE.value, "completeness_issues": issues}


def _duplicate(confidence: str, chore_id: str | None, reasoning: str) -> dict[str, Any]:
    return {
        "duplicate_check": {
            "confidence": confidence,
            "existing_chore_id": chore_id,
            "reasoning": reasoning,
        }
    }


def _compare_by_shape(draft: dict[str, Any], existing: list[dict]) -> dict[str, Any]:
    new_obj = normalize_shape(draft.get("object"))
    new_qual = normalize_shape(draft.get("qualifier"))
    best = _best_shape_match(draft["title"], new_obj, new_qual, existing)
    if best is None:
        log.info(
            "tasks_dedup_code_decision",
            confidence="none",
            new_object=new_obj,
            new_qualifier=new_qual,
        )
        return _duplicate("none", None, "No existing chore shares this object+qualifier.")
    confidence, chore_id, reason = best
    log.info(
        "tasks_dedup_code_decision",
        confidence=confidence,
        existing_id=chore_id,
        new_object=new_obj,
        new_qualifier=new_qual,
    )
    return _duplicate(confidence, chore_id, reason)


def _describe_recurrence(rule: dict[str, Any]) -> str:
    days = f" on {','.join(rule['byday'])}" if rule.get("byday") else ""
    return (rule.get("frequency") or "?").lower() + days


def _pick_chore_id(candidate: str, taken: set[str]) -> str:
    """Pick a free chore id, suffixing -2, -3, ... on slug collisions."""
    if candidate not in taken:
        return candidate
    n = 2
    while f"{candidate}-{n}" in taken:
        n += 1
    return f"{candidate}-{n}"


def _best_shape_match(
    new_title: str,
    new_obj: str | None,
    new_qual: str | None,
    existing: list[dict],
) -> tuple[str, str, str] | None:
    """Return (confidence, chore_id, reason) for the strongest shape match.

    None if no existing chore matches at any confidence level. Stops early
    when a 'high' match is found.
    """
    rank = {"high": 2, "medium": 1, "none": 0}
    best: tuple[str, str, str] | None = None
    for c in existing:
        ex_obj = normalize_shape(c.get("object"))
        ex_qual = normalize_shape(c.get("qualifier"))
        verdict = shape_verdict(new_obj, new_qual, ex_obj, ex_qual)
        if verdict == "none":
            continue
        reason = shape_reason(new_title, c.get("title", c["id"]), new_qual, verdict)
        candidate = (verdict, c["id"], reason)
        if best is None or rank[verdict] > rank[best[0]]:
            best = candidate
        if verdict == "high":
            break
    return best
