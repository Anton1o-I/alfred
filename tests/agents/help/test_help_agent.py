from __future__ import annotations

import pytest

from alfred.agents.calendar.agent import CalendarAgent
from alfred.agents.curator.agent import CuratorAgent
from alfred.agents.help.agent import HelpAgent
from alfred.agents.meals.agent import MealsAgent
from alfred.agents.tasks.agent import TasksAgent
from scaffold.agents.base import AgentContext
from scaffold.agents.registry import AgentRegistry
from scaffold.core.models import LLMResponse, TokenUsage

AGENTS = [CalendarAgent, CuratorAgent, TasksAgent, MealsAgent]


class _StubLLM:
    def __init__(self, answer: str | Exception) -> None:
        self._answer = answer

    async def complete(self, **_: object) -> LLMResponse:
        if isinstance(self._answer, Exception):
            raise self._answer
        return LLMResponse(content=self._answer, usage=TokenUsage())


async def _ask(answer: str | Exception, *classes: type) -> str:
    registry = AgentRegistry()
    for cls in classes:
        registry.register(cls.__new__(cls))  # only class attributes are used
    agent = HelpAgent(registry, _StubLLM(answer))
    registry.register(agent)
    return (await agent.run("a question", AgentContext())).message


async def test_overview_covers_registered_agents_only() -> None:
    reply = await _ask("general", TasksAgent, MealsAgent)
    assert "Chores and tasks" in reply
    assert "Recipes and shopping" in reply
    assert "Calendar" not in reply


async def test_overview_admits_what_is_missing() -> None:
    assert "Not yet: showing what's on the calendar." in await _ask("general", CalendarAgent)


async def test_one_area_shows_more_on_that_area() -> None:
    reply = await _ask("Recipes and shopping.", *AGENTS)
    assert "party of 12" in reply
    assert "Chores" not in reply


@pytest.mark.parametrize("answer", ["Space travel", RuntimeError("model is down")])
async def test_overview_is_the_fallback(answer: str | Exception) -> None:
    assert "Chores and tasks" in await _ask(answer, *AGENTS)


@pytest.mark.parametrize("cls", AGENTS)
def test_every_agent_explains_itself(cls: type) -> None:
    assert cls.help_info is not None
