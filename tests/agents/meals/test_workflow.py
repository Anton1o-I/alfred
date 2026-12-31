"""Workflow behavior around the model: overrides, failures, fences."""

from __future__ import annotations

from pathlib import Path

import pytest

from alfred.agents.meals import workflow
from alfred.agents.meals.agent import MealsAgent
from alfred.agents.meals.household import MealsConfig
from alfred.agents.meals.outcomes import MealAction, Outcome
from alfred.agents.meals.schemas import ShoppingItem
from alfred.agents.meals.workflow import CommandHandlers, CommandItem, MealCommand
from scaffold.agents.base import AgentContext
from scaffold.routing.clients import LiteLLMClient
from scaffold.storage.database import Database


@pytest.fixture
async def db():
    database = Database(":memory:")
    await database.initialize()
    yield database
    await database.close()


def _agent(db: Database, monkeypatch: pytest.MonkeyPatch, answer: MealCommand | Exception):
    async def run(self: object, text: str, usage: object = None) -> MealCommand:  # noqa: ARG001
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(workflow.TypedPrompt, "run", run)
    client = LiteLLMClient(base_url="http://localhost:1", api_key="unused")
    return MealsAgent(db, client, MealsConfig.load(Path("config")))


async def test_running_out_adds_even_if_the_model_says_bought(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    item = CommandItem(**ShoppingItem(item="paper towels").model_dump())
    agent = _agent(db, monkeypatch, MealCommand(action=MealAction.CHECK_ITEMS, items=[item]))
    result = await agent.run("we're out of paper towels", AgentContext())
    assert result.message == "Added paper towels."


async def test_model_failure_is_a_plain_apology(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = _agent(db, monkeypatch, RuntimeError("quoted private text"))
    result = await agent.run("hello", AgentContext())
    assert result.data["outcome"] == Outcome.ERROR
    assert "private" not in result.message


async def test_approving_with_nothing_waiting(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = _agent(db, monkeypatch, MealCommand(action=MealAction.APPROVE_DRAFT))
    result = await agent.run("save", AgentContext())
    assert result.data["outcome"] == Outcome.NEEDS_INPUT


def test_every_action_is_handled_somewhere() -> None:
    elsewhere = {
        MealAction.NEW_RECIPE,
        MealAction.REVISE,
        MealAction.NOT_AVAILABLE,
        MealAction.UNCLEAR,
    }
    handled = set(CommandHandlers(None, None)._by_action)
    assert handled | elsewhere == set(MealAction)
