"""Typed calls to the local model for the meals agent."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict
from pydantic_ai import Agent, NativeOutput
from pydantic_ai.usage import RunUsage

from alfred.prompts.registry import load_prompt
from scaffold.routing.typed_models import chat_model

if TYPE_CHECKING:
    from scaffold.routing.clients import LiteLLMClient

MODEL_NAME = "local-default"
_OUTPUT_RETRIES = 2


def _require_every_field(schema: dict[str, Any]) -> None:
    schema["required"] = list(schema["properties"])


class ModelReply(BaseModel):
    """Base for anything the model fills in.

    Every field is mandatory in the schema it sees, even ones with a default,
    because it silently skips optional ones. Unknowns come back as null.
    """

    model_config = ConfigDict(json_schema_extra=_require_every_field)


class TypedPrompt[T: BaseModel]:
    """A registry prompt bound to the type it must return."""

    def __init__(self, client: LiteLLMClient, prompt_id: str, output_type: type[T]) -> None:
        self._agent = Agent(
            model=chat_model(client, MODEL_NAME),
            # Constrains the reply to the schema. With the default (tool) mode the
            # local model sometimes calls a tool named after a meals action.
            output_type=NativeOutput(output_type),
            system_prompt=load_prompt(prompt_id).body,
            output_retries=_OUTPUT_RETRIES,
        )

    async def run(self, text: str, usage: RunUsage | None = None) -> T:
        result = await self._agent.run(text, usage=usage)
        return result.output
