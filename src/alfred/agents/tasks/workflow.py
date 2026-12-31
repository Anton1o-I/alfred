"""Tasks workflow: how the steps connect.

The steps live in one file per action: create.py, complete.py, delete.py,
update.py and listing.py. targets.py finds the chore that a complete, delete or
update is about. The model reads messages and picks chores. Everything else,
including checks, saving and reply wording, is code.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

import structlog
from langgraph.graph import END, StateGraph
from opentelemetry import trace

from alfred.agents.tasks.complete import CompleteSteps
from alfred.agents.tasks.create import CreateSteps
from alfred.agents.tasks.delete import DeleteSteps
from alfred.agents.tasks.listing import ListSteps
from alfred.agents.tasks.outcomes import Outcome
from alfred.agents.tasks.renderers import render_reply_html, render_reply_plain
from alfred.agents.tasks.replies import build_payload, resolve_outcome
from alfred.agents.tasks.specialists import SpecialistRegistry
from alfred.agents.tasks.state import TasksState
from alfred.agents.tasks.targets import TargetSteps
from alfred.agents.tasks.update import UpdateSteps
from alfred.prompts import load_prompt

if TYPE_CHECKING:
    from alfred.agents.tasks.schemas import IntentClassification
    from alfred.agents.tasks.specialists import Specialist
    from alfred.agents.tasks.store import ChoreStore
    from scaffold.routing.clients import LiteLLMClient

log = structlog.get_logger()
tracer = trace.get_tracer("alfred.tasks.workflow")

_OI_SPAN_KIND = "openinference.span.kind"

_FIRST_STEP = {
    "create": "parse_chore_draft",
    "complete": "parse_target_reference",
    "delete": "parse_target_reference",
    "update": "parse_chore_update",
    "list": "render_pending_summary",
}


def _traced_node(
    name: str,
    fn: Callable[[TasksState], Any],
) -> Callable[[TasksState], Any]:
    """Wrap a node coroutine so each invocation emits a CHAIN child span.

    The parent AGENT span is set by TasksAgent.run; this adds one CHAIN
    span per node with action/outcome attributes for Phoenix.
    """

    async def wrapper(state: TasksState) -> Any:
        with tracer.start_as_current_span(f"tasks.{name}") as span:
            span.set_attribute(_OI_SPAN_KIND, "CHAIN")
            span.set_attribute("alfred.node", name)
            action = state.get("action") if isinstance(state, dict) else None
            if action:
                span.set_attribute("alfred.action", action)
            result = await fn(state)
            if isinstance(result, dict):
                outcome = result.get("outcome")
                if outcome:
                    span.set_attribute("alfred.outcome", outcome)
            return result

    wrapper.__name__ = getattr(fn, "__name__", name)
    return wrapper


def _context(store: ChoreStore, timezone_name: str, now: Callable[[], datetime]) -> Any:
    async def enrich_context(_state: TasksState) -> dict[str, Any]:
        today = now().date()
        return {
            "today_iso": today.isoformat(),
            "today_day_of_week": today.strftime("%A"),
            "timezone_name": timezone_name,
            "active_chores": [
                {
                    "id": c.id,
                    "title": c.title,
                    "assignee": c.assignee,
                    "recurrence_type": c.recurrence_type,
                    "recurrence_rule": c.recurrence_rule,
                    "object": c.object,
                    "qualifier": c.qualifier,
                }
                for c in await store.list_active_chores()
            ],
        }

    return enrich_context


def _intent_classifier(specialist: Specialist[IntentClassification]) -> Any:
    async def classify_intent(state: TasksState) -> dict[str, Any]:
        prompt = load_prompt("tasks.intent").fill(email_body=state["email_body"])
        invocation = await specialist.invoke(prompt, state)
        intent = invocation.output
        if intent is None:
            return {
                "outcome": Outcome.ERROR.value,
                "error_message": "intent classification failed",
                **invocation.updates,
            }
        log.info(
            "tasks_intent_classified",
            action=intent.action,
            complexity=intent.complexity,
            reasoning=intent.reasoning[:120],
            list_target=intent.list_target.reference if intent.list_target else None,
        )
        updates = {
            "action": intent.action,
            "complexity": intent.complexity,
            **invocation.updates,
        }
        whose = intent.list_target.reference.strip() if intent.list_target else ""
        if intent.action == "list" and whose:
            updates["list_target"] = {"reference": whose}
        return updates

    return classify_intent


def route_after_intent(state: TasksState) -> str:
    return _FIRST_STEP.get(state.get("action", ""), "mark_clarification")


async def mark_clarification(_state: TasksState) -> dict[str, Any]:
    return {"outcome": Outcome.CLARIFICATION.value}


def _reply_builder(names: Mapping[str, str]) -> Any:
    async def build_reply(state: TasksState) -> dict[str, Any]:
        outcome, mismatch_key = resolve_outcome(state)
        if mismatch_key is not None:
            log.warning(
                "tasks_build_reply_outcome_mismatch",
                populated=mismatch_key,
                state_outcome=state.get("outcome"),
                rendering_as=outcome,
            )
        log.info(
            "tasks_build_reply",
            outcome=outcome,
            has_created=bool(state.get("created_chore")),
            has_completed=bool(state.get("completed_chore")),
            has_deleted=bool(state.get("deleted_chore")),
            has_updated=bool(state.get("updated_chore")),
        )
        payload = build_payload(state, names)
        return {
            "reply_plain": render_reply_plain(payload),
            "reply_html": render_reply_html(payload),
        }

    return build_reply


def build_tasks_graph(
    store: ChoreStore,
    timezone_name: str,
    litellm_client: LiteLLMClient,
    model_name: str = "local-default",
    now_fn: Callable[[], datetime] | None = None,
    assignee_names: dict[str, str] | None = None,
) -> Any:
    """Build the steps and connect them.

    `now_fn` replaces the clock in simulations. `assignee_names` maps
    "primary" and "secondary" to the names people use, both when reading
    messages and in replies.
    """
    names = assignee_names or {}
    now = now_fn or (lambda: datetime.now(ZoneInfo(timezone_name)))
    models = SpecialistRegistry.build(litellm_client, model_name)
    create = CreateSteps(store, models.parse, models.dedup, names)
    target = TargetSteps(models.target_parse, models.target_match)
    complete = CompleteSteps(store, litellm_client)
    update = UpdateSteps(store, models.update_parse, names)

    graph = StateGraph(TasksState)
    steps = {
        "enrich_context": _context(store, timezone_name, now),
        "classify_intent": _intent_classifier(models.intent),
        "parse_chore_draft": create.parse,
        "check_for_duplicates": create.check_duplicates,
        "validate_chore": create.validate,
        "write_chore": create.write,
        "mark_duplicate_high": create.already_exists,
        "mark_duplicate_medium": create.ask_if_duplicate,
        "parse_target_reference": target.parse,
        "reason_about_target_match": target.match,
        "mark_target_needs_confirmation": target.ask_to_confirm,
        "mark_target_not_found": target.not_found,
        "write_completion": complete.write,
        "generate_completion_cheer": complete.cheer,
        "soft_delete_chore_action": DeleteSteps(store).remove,
        "parse_chore_update": update.parse,
        "apply_chore_update": update.apply,
        "render_pending_summary": ListSteps(store, names, timezone_name, now).summarize,
        "mark_clarification": mark_clarification,
        "build_reply": _reply_builder(names),
    }
    for name, step in steps.items():
        graph.add_node(name, _traced_node(name, step))
    _connect(graph)
    return graph.compile()


def _connect(graph: StateGraph) -> None:
    graph.set_entry_point("enrich_context")
    graph.add_edge("enrich_context", "classify_intent")
    graph.add_edge("write_completion", "generate_completion_cheer")
    for last in (
        "write_chore",
        "mark_duplicate_high",
        "mark_duplicate_medium",
        "generate_completion_cheer",
        "soft_delete_chore_action",
        "apply_chore_update",
        "render_pending_summary",
        "mark_target_needs_confirmation",
        "mark_target_not_found",
        "mark_clarification",
    ):
        graph.add_edge(last, "build_reply")
    graph.add_edge("build_reply", END)

    match = "reason_about_target_match"
    for step, route, targets in (
        ("classify_intent", route_after_intent, {*_FIRST_STEP.values(), "mark_clarification"}),
        ("parse_chore_draft", CreateSteps.after_parse, {"check_for_duplicates", "build_reply"}),
        (
            "check_for_duplicates",
            CreateSteps.after_dedup,
            {"mark_duplicate_high", "mark_duplicate_medium", "validate_chore"},
        ),
        ("validate_chore", CreateSteps.after_validate, {"write_chore", "build_reply"}),
        ("parse_target_reference", TargetSteps.after_parse, {match, "build_reply"}),
        ("parse_chore_update", UpdateSteps.after_parse, {match, "build_reply"}),
        (
            match,
            TargetSteps.after_match,
            {
                "write_completion",
                "soft_delete_chore_action",
                "apply_chore_update",
                "mark_target_needs_confirmation",
                "mark_target_not_found",
                "mark_clarification",
            },
        ),
    ):
        graph.add_conditional_edges(step, route, sorted(targets))
