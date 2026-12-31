"""Router: limited to real agents, and never dispatches when nothing fits."""

from __future__ import annotations

from typing import Any

import pytest

from scaffold.agents.base import AgentBase, AgentContext, AgentResult
from scaffold.agents.registry import AgentRegistry
from scaffold.core.models import LLMResponse, TokenUsage
from scaffold.orchestrator.nodes import create_intent_classifier


class _Calendar(AgentBase):
    name = "calendar"
    description = "schedules"

    async def run(self, message: str, context: AgentContext) -> AgentResult:  # noqa: ARG002
        return AgentResult(message="")


class _StubLLM:
    def __init__(self, content: str) -> None:
        self._content = content
        self.calls: list[dict[str, Any]] = []

    async def complete(self, **kwargs: Any) -> LLMResponse:
        self.calls.append(kwargs)
        return LLMResponse(content=self._content, usage=TokenUsage())


async def _route(content: str, **state: str) -> tuple[dict[str, Any], _StubLLM]:
    registry = AgentRegistry()
    registry.register(_Calendar())
    llm = _StubLLM(content)
    classify = create_intent_classifier(llm, registry, "Agents:\n{agents}")
    return await classify({"user_message": "any meetings today?", **state}), llm


async def test_routes_to_the_chosen_agent() -> None:
    result, llm = await _route('{"agent": "calendar"}')
    assert result["target_agent"] == "calendar"
    allowed = llm.calls[0]["json_schema"]["properties"]["agent"]["enum"]
    assert allowed == ["calendar", "none"]


@pytest.mark.parametrize(
    "content", ['{"agent": "none"}', '{"agent": "meals"}', "calendar meetings", "[]", ""]
)
async def test_fails_closed(content: str) -> None:
    result, _ = await _route(content)
    assert (result["target_agent"], result["status"]) == ("", "unroutable")


async def test_router_is_told_who_spoke_last() -> None:
    _, llm = await _route('{"agent": "calendar"}', previous_agent="calendar")
    assert "last turn came from: calendar" in llm.calls[0]["system"]
    _, llm = await _route('{"agent": "calendar"}')
    assert "came from" not in llm.calls[0]["system"]
