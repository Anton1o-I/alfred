"""Builds the typed model calls, and picks local or cloud for each one."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel
from pydantic_ai import Agent

from alfred.prompts import load_prompt
from scaffold.routing.typed_models import chat_model

if TYPE_CHECKING:
    from pydantic_ai.usage import RunUsage

    from alfred.agents.calendar.state import CalendarState
    from scaffold.routing.clients import LiteLLMClient

CLOUD_MODEL = "cloud-default"
_COMPLEX = "complex"


def make_specialist[T: BaseModel](
    client: LiteLLMClient, model_name: str, output_type: type[T]
) -> Agent[None, T]:
    return Agent(
        model=chat_model(client, model_name),
        output_type=output_type,
        system_prompt=load_prompt("shared.typed_output").text,
    )


@dataclass(frozen=True)
class SpecialistPair[T: BaseModel]:
    """The same call on the local and the cloud model."""

    local: Agent[None, T]
    cloud: Agent[None, T]
    local_name: str

    @classmethod
    def build(
        cls, client: LiteLLMClient, local_name: str, output_type: type[T]
    ) -> SpecialistPair[T]:
        return cls(
            make_specialist(client, local_name, output_type),
            make_specialist(client, CLOUD_MODEL, output_type),
            local_name,
        )

    def pick(self, state: CalendarState) -> tuple[Agent[None, T], str]:
        """The agent to use and its model name. Only complex requests go to the cloud."""
        if state.get("complexity") == _COMPLEX:
            return self.cloud, CLOUD_MODEL
        return self.local, self.local_name


def add_usage(state: CalendarState | dict[str, Any], usage: RunUsage) -> dict[str, int]:
    """State updates that add one model call to the running token totals."""
    return {
        "input_tokens": state.get("input_tokens", 0) + (usage.input_tokens or 0),
        "output_tokens": state.get("output_tokens", 0) + (usage.output_tokens or 0),
    }
