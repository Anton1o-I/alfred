"""Progress wording must stay in step with the real graphs' node names."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from alfred.agents.calendar.workflow import build_calendar_graph
from alfred.agents.meals.agent import MealsAgent
from alfred.agents.meals.household import MealsConfig
from alfred.agents.tasks.workflow import build_tasks_graph
from alfred.chat.progress import AGENT_STEPS, describe
from scaffold.orchestrator.progress import ProgressEvent
from scaffold.routing.clients import LiteLLMClient


def _nodes(agent: str) -> set[str]:
    client = LiteLLMClient(base_url="http://localhost:1", api_key="unused")
    if agent == "meals":
        meals = MealsAgent(SimpleNamespace(), client, MealsConfig(serving_rules=[]), [])
        return set(meals._graph.get_graph().nodes)
    common = {"timezone_name": "UTC", "litellm_client": client, "model_name": "local-default"}
    if agent == "calendar":
        graph = build_calendar_graph(calendar_client=SimpleNamespace(), **common)
    else:
        graph = build_tasks_graph(store=SimpleNamespace(), assignee_names={}, **common)
    return set(graph.get_graph().nodes)


@pytest.mark.parametrize("agent", sorted(AGENT_STEPS))
def test_every_described_step_exists_in_the_agent_graph(agent: str) -> None:
    assert set(AGENT_STEPS[agent]) <= _nodes(agent)


def test_describe_picks_wording_by_level() -> None:
    assert describe(ProgressEvent("classify_intent", "", nested=False)) == "Reading your message…"
    # Same node name inside an agent's graph is a different, unlisted step.
    assert describe(ProgressEvent("classify_intent", "tasks", nested=True)) is None
    assert describe(ProgressEvent("execute_agent", "tasks", nested=False)) is not None
    assert describe(ProgressEvent("execute_agent", "brand_new", nested=False)) is None
