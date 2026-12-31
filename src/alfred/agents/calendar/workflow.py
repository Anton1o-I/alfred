"""Calendar workflow: how the steps connect.

The steps themselves live in one file per action: create.py, delete.py,
update.py and query.py. matching.py is shared by delete and update.

The model only reads messages and picks events. Dates, checks, calendar writes
and reply wording are code.

Graph:

    START
      │
      ▼
    enrich_with_date_context          (pure code)
      │
      ▼
    classify_intent                   (LLM: typed action enum)
      │
      ├─ action=create   ──▶ parse_event ─▶ validate ─┬─▶ build_reply (clarify)
      │                                                │
      │                                                ▼
      │                                       check_conflicts ─┬─▶ build_reply (conflict)
      │                                                        │
      │                                                        ▼
      │                                                   create_event
      │                                                        │
      │                                                        ▼
      │                                                   build_reply (confirmation)
      │
      ├─ action=delete   ──▶ parse_delete_target ─▶ … ──▶ build_reply
      ├─ action=update   ──▶ parse_update_target ─▶ … ──▶ build_reply
      ├─ action=query    ──▶ parse_question ─▶ answer_question ──▶ build_reply
      └─ action=clarify  ──▶ mark_clarification ──▶ build_reply
                                                        │
                                                        ▼
                                                       END
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

import structlog
from langgraph.graph import END, StateGraph
from opentelemetry import trace

from alfred.agents.calendar.create import CreateSteps
from alfred.agents.calendar.delete import DeleteSteps
from alfred.agents.calendar.matching import EventMatcher
from alfred.agents.calendar.outcomes import Outcome
from alfred.agents.calendar.query import CalendarQueries, ChoreLookup
from alfred.agents.calendar.replies import build_reply_pair
from alfred.agents.calendar.schemas import (
    CalendarQuestion,
    DeleteTarget,
    EventDraft,
    EventMatchDecision,
    EventMatches,
    IntentClassification,
    UpdateEventDraft,
)
from alfred.agents.calendar.specialists import SpecialistPair, add_usage, make_specialist
from alfred.agents.calendar.state import UPCOMING_DAYS, CalendarState
from alfred.agents.calendar.update import UpdateSteps
from alfred.prompts import load_prompt

if TYPE_CHECKING:
    from collections.abc import Callable

    from pydantic_ai import Agent

    from alfred.agents.calendar.google_client import GoogleCalendarClient
    from alfred.agents.calendar.icloud_client import IcloudCalendarClient
    from scaffold.routing.clients import LiteLLMClient

    CalendarClient = IcloudCalendarClient | GoogleCalendarClient

log = structlog.get_logger()
tracer = trace.get_tracer("alfred.calendar.workflow")

# openinference's span-kind attribute. Phoenix uses this to label/color
# spans in its UI; without it spans show up as "unknown type".
_OI_SPAN_KIND = "openinference.span.kind"


def _traced_node(name: str, fn):
    """Wrap a graph node so each invocation emits a CHAIN child span.

    The parent span is set by CalendarAgent.run (kind=AGENT) so the whole
    workflow appears as one trace with the node spans as children.
    """

    async def wrapper(state):  # type: ignore[no-untyped-def]
        with tracer.start_as_current_span(f"calendar.{name}") as span:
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


_FIRST_STEP = {
    "create": "parse_event",
    "delete": "parse_delete_target",
    "update": "parse_update_target",
    "query": "parse_question",
}


def route_after_intent(state: CalendarState) -> str:
    return _FIRST_STEP.get(state.get("action", ""), "mark_clarification")


def _date_context(timezone_name: str, now_fn: Callable[[], datetime] | None) -> Any:
    async def enrich_with_date_context(_state: CalendarState) -> dict[str, Any]:
        now = now_fn() if now_fn is not None else datetime.now(ZoneInfo(timezone_name))
        days = [now.date() + timedelta(days=i) for i in range(UPCOMING_DAYS)]
        return {
            "today_iso": days[0].isoformat(),
            "today_day_of_week": days[0].strftime("%A"),
            "timezone_name": timezone_name,
            "upcoming_days": [
                {"offset_days": i, "iso_date": d.isoformat(), "day_of_week": d.strftime("%A")}
                for i, d in enumerate(days)
            ],
        }

    return enrich_with_date_context


def _intent_classifier(agent: Agent[None, IntentClassification]) -> Any:
    async def classify_intent(state: CalendarState) -> dict[str, Any]:
        prompt = load_prompt("calendar.intent").fill(email_body=state["email_body"])
        result = await agent.run(prompt)
        intent = result.output
        log.info(
            "calendar_intent_classified",
            action=intent.action,
            complexity=intent.complexity,
            reasoning=intent.reasoning[:120],
        )
        return {
            "action": intent.action,
            "complexity": intent.complexity,
            **add_usage(state, result.usage()),
        }

    return classify_intent


async def mark_needs_confirmation(state: CalendarState) -> dict[str, Any]:
    """Shared by delete and update. The parse step recorded which one this is."""
    if state.get("intent_kind") == "update":
        return {"outcome": Outcome.UPDATE_NEEDS_CONFIRMATION.value}
    return {"outcome": Outcome.DELETE_NEEDS_CONFIRMATION.value}


async def mark_clarification(_state: CalendarState) -> dict[str, Any]:
    return {"outcome": Outcome.CLARIFICATION.value}


async def build_reply(state: CalendarState) -> dict[str, Any]:
    plain, html = build_reply_pair(dict(state))
    return {"reply_plain": plain, "reply_html": html}


def build_calendar_graph(
    calendar_client: CalendarClient,
    timezone_name: str,
    litellm_client: LiteLLMClient,
    model_name: str = "local-default",
    now_fn: Any = None,
    find_chores: ChoreLookup | None = None,
) -> Any:
    """Build the steps and connect them.

    `now_fn` replaces the clock in simulations. `find_chores` lets questions
    such as "what do I have today?" cover chores.
    """

    def pair(output_type: type) -> SpecialistPair:
        return SpecialistPair.build(litellm_client, model_name, output_type)

    def local(output_type: type) -> Agent:
        return make_specialist(litellm_client, model_name, output_type)

    matcher = EventMatcher(calendar_client, pair(EventMatchDecision))
    create = CreateSteps(calendar_client, pair(EventDraft))
    delete = DeleteSteps(calendar_client, pair(DeleteTarget), matcher)
    update = UpdateSteps(calendar_client, pair(UpdateEventDraft), matcher)
    # Sorting messages and answering questions always stay on the local model.
    queries = CalendarQueries(
        calendar=calendar_client,
        question_agent=local(CalendarQuestion),
        match_agent=local(EventMatches),
        find_chores=find_chores,
        now_fn=now_fn,
    )

    graph = StateGraph(CalendarState)
    steps = {
        "enrich_with_date_context": _date_context(timezone_name, now_fn),
        "classify_intent": _intent_classifier(local(IntentClassification)),
        "parse_event": create.parse,
        "validate_event": create.validate,
        "check_conflicts": create.check_conflicts,
        "create_event": create.book,
        "parse_delete_target": delete.parse,
        "fetch_candidates_for_delete": delete.find,
        "reason_about_delete_match": delete.match,
        "delete_event_action": delete.remove,
        "mark_delete_not_found": delete.not_found,
        "parse_update_target": update.parse,
        "fetch_candidates_for_update": update.find,
        "reason_about_update_match": update.match,
        "update_event_action": update.apply,
        "mark_update_not_found": update.not_found,
        "parse_question": queries.parse,
        "answer_question": queries.answer,
        "mark_needs_confirmation": mark_needs_confirmation,
        "mark_clarification": mark_clarification,
        "build_reply": build_reply,
    }
    for name, step in steps.items():
        graph.add_node(name, _traced_node(name, step))
    _connect(graph)
    return graph.compile()


def _connect(graph: StateGraph) -> None:
    graph.set_entry_point("enrich_with_date_context")
    for before, after in (
        ("enrich_with_date_context", "classify_intent"),
        ("parse_event", "validate_event"),
        ("check_conflicts", "create_event"),
        ("parse_delete_target", "fetch_candidates_for_delete"),
        ("fetch_candidates_for_delete", "reason_about_delete_match"),
        ("fetch_candidates_for_update", "reason_about_update_match"),
        ("parse_question", "answer_question"),
    ):
        graph.add_edge(before, after)
    for last in (
        "create_event",
        "delete_event_action",
        "mark_delete_not_found",
        "update_event_action",
        "mark_update_not_found",
        "answer_question",
        "mark_needs_confirmation",
        "mark_clarification",
    ):
        graph.add_edge(last, "build_reply")
    graph.add_edge("build_reply", END)

    for step, route, targets in (
        ("classify_intent", route_after_intent, [*_FIRST_STEP.values(), "mark_clarification"]),
        ("validate_event", CreateSteps.after_validate, ["build_reply", "check_conflicts"]),
        (
            "reason_about_delete_match",
            DeleteSteps.after_match,
            ["delete_event_action", "mark_needs_confirmation", "mark_delete_not_found",
             "build_reply"],
        ),
        (
            "parse_update_target",
            UpdateSteps.after_parse,
            ["fetch_candidates_for_update", "build_reply"],
        ),
        (
            "reason_about_update_match",
            UpdateSteps.after_match,
            ["update_event_action", "mark_needs_confirmation", "mark_update_not_found",
             "build_reply"],
        ),
    ):
        graph.add_conditional_edges(step, route, targets)
