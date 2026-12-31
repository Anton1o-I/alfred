"""Orchestrator.handle: progress events, and message text kept out of logs."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TypedDict

import pytest
from langgraph.graph import END, StateGraph
from structlog.testing import capture_logs

from scaffold.agents.base import AgentBase, AgentContext, AgentResult
from scaffold.agents.registry import AgentRegistry
from scaffold.audit.logger import AuditLogger
from scaffold.budget.policies import BudgetPolicy
from scaffold.budget.tracker import BudgetTracker
from scaffold.core.config import AgentConfig, BudgetConfig
from scaffold.core.constants import RequestSource
from scaffold.core.models import AgentRequest, LLMResponse, TokenUsage
from scaffold.orchestrator.orchestrator import Orchestrator
from scaffold.orchestrator.progress import ProgressEvent
from scaffold.storage.database import Database


class _InnerState(TypedDict, total=False):
    text: str


class _GraphAgent(AgentBase):
    """Runs its own LangGraph, like the calendar and tasks agents do."""

    name = "tasks"
    description = "chores"

    def __init__(self) -> None:
        async def write_chore(state: _InnerState) -> _InnerState:
            return {"text": f"did: {state['text']}"}

        graph = StateGraph(_InnerState)
        graph.add_node("write_chore", write_chore)
        graph.set_entry_point("write_chore")
        graph.add_edge("write_chore", END)
        self._graph = graph.compile()

    async def run(self, message: str, context: AgentContext) -> AgentResult:  # noqa: ARG002
        result = await self._graph.ainvoke({"text": message})
        return AgentResult(message=result["text"])


class _StubLLM:
    async def complete(self, **_: object) -> LLMResponse:
        return LLMResponse(content='{"agent": "tasks"}', usage=TokenUsage())


@pytest.fixture
async def db(tmp_path: Path):
    database = Database(str(tmp_path / "test.db"))
    await database.initialize()
    yield database
    await database.close()


@pytest.fixture
def orchestrator(db: Database) -> Orchestrator:
    registry = AgentRegistry()
    registry.register(_GraphAgent(), AgentConfig(name="tasks", description="chores"))
    return Orchestrator(
        client=_StubLLM(),
        registry=registry,
        budget_policy=BudgetPolicy(BudgetConfig(), db),
        budget_tracker=BudgetTracker(db),
        audit_logger=AuditLogger(db),
        notification_service=None,
        router_prompt="Agents: {agents}",
    )


@pytest.mark.asyncio
async def test_progress_covers_router_and_agent_steps(orchestrator: Orchestrator) -> None:
    events: list[ProgressEvent] = []
    request = AgentRequest(source=RequestSource.CHAT, user_message="sweep")
    response = await orchestrator.handle(request, on_progress=events.append)
    assert response.message == "did: sweep"
    assert response.agent_name == "tasks"
    assert events == [
        ProgressEvent("classify_intent", "", nested=False),
        ProgressEvent("check_budget", "tasks", nested=False),
        ProgressEvent("execute_agent", "tasks", nested=False),
        ProgressEvent("write_chore", "tasks", nested=True),
    ]


@pytest.mark.asyncio
async def test_result_is_the_same_with_and_without_progress(orchestrator: Orchestrator) -> None:
    request = AgentRequest(source=RequestSource.CHAT, user_message="sweep")
    plain = await orchestrator.handle(request)
    streamed = await orchestrator.handle(request, on_progress=lambda _: None)
    assert plain == streamed


@pytest.mark.parametrize(
    ("source", "kept"),
    [(RequestSource.CHAT, False), (RequestSource.EMAIL, False), (RequestSource.CLI, True)],
)
@pytest.mark.asyncio
async def test_private_sources_leave_no_text_in_logs(
    orchestrator: Orchestrator, db: Database, source: RequestSource, kept: bool
) -> None:
    with capture_logs() as logs:
        await orchestrator.handle(AgentRequest(source=source, user_message="secret-phrase"))
    rows = await db.fetch_all("SELECT * FROM audit_log")
    assert ("secret-phrase" in json.dumps(rows)) is kept
    assert ("secret-phrase" in str(logs)) is kept
