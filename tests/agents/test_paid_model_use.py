"""Calendar and chores stay on the local model. The digest names the model that wrote it."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic_ai import Agent
from pydantic_ai.models.test import TestModel

from alfred.agents.calendar import specialists as calendar_specialists
from alfred.agents.calendar.workflow import build_calendar_graph
from alfred.agents.curator.agent import CandidateItem, SynthesisOutput, _synthesize_item
from alfred.agents.tasks import specialists as tasks_specialists
from alfred.agents.tasks.workflow import build_tasks_graph


@pytest.mark.parametrize(
    ("module", "build"),
    [
        (calendar_specialists, lambda: build_calendar_graph(None, "UTC", None)),
        (tasks_specialists, lambda: build_tasks_graph(None, "UTC", None)),
    ],
    ids=["calendar", "tasks"],
)
def test_only_the_local_model_is_used(monkeypatch: Any, module: Any, build: Any) -> None:
    used: list[str] = []

    def record(_client: Any, model_name: str) -> TestModel:
        used.append(model_name)
        return TestModel()

    monkeypatch.setattr(module, "chat_model", record)
    build()
    assert used and set(used) == {"local-default"}


async def test_synthesis_reports_the_model_that_answered() -> None:
    item = CandidateItem(source_name="s", title="t", url="u", summary="x", published=None)
    agent = Agent(TestModel(model_name="backup"), output_type=SynthesisOutput)
    _, output, used = await _synthesize_item(agent, item, {}, model_name="cloud-default")
    assert output is not None
    assert used == "backup"
