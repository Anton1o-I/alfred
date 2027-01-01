"""Builds the typed model calls. All of them run on the local model."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pydantic import BaseModel
from pydantic_ai import Agent

from alfred.prompts import load_prompt
from scaffold.routing.typed_models import chat_model, form

if TYPE_CHECKING:
    from pydantic_ai.usage import RunUsage

    from alfred.agents.calendar.state import CalendarState
    from scaffold.routing.clients import LiteLLMClient


def make_specialist[T: BaseModel](
    client: LiteLLMClient, model_name: str, output_type: type[T]
) -> Agent[None, T]:
    return Agent(
        model=chat_model(client, model_name),
        output_type=form(output_type),
        system_prompt=load_prompt("shared.typed_output").text,
    )


def add_usage(state: CalendarState | dict[str, Any], usage: RunUsage) -> dict[str, int]:
    """State updates that add one model call to the running token totals."""
    return {
        "input_tokens": state.get("input_tokens", 0) + (usage.input_tokens or 0),
        "output_tokens": state.get("output_tokens", 0) + (usage.output_tokens or 0),
    }
