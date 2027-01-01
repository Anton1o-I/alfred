"""Typed calls to a model through the gateway: text in, a filled-in form out."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict
from pydantic_ai import Agent, NativeOutput
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.openai import OpenAIProvider
from pydantic_ai.usage import RunUsage

if TYPE_CHECKING:
    from scaffold.routing.clients import LiteLLMClient

LOCAL_MODEL = "local-default"
_OUTPUT_RETRIES = 2
_SCHEMA_PROMPT = "Reply with JSON that fits this schema. Include every field.\n\n{schema}"


def chat_model(client: LiteLLMClient, model_name: str) -> OpenAIChatModel:
    """A Pydantic AI model that shares the gateway client and its safeguards."""
    return OpenAIChatModel(
        model_name=model_name, provider=OpenAIProvider(openai_client=client.openai)
    )


def _require_every_field(schema: dict[str, Any]) -> None:
    schema["required"] = list(schema["properties"])


class ModelReply(BaseModel):
    """Base for anything the model fills in.

    Every field is mandatory in the schema it sees, even ones with a default,
    because it silently skips optional ones. Unknowns come back as null.
    """

    model_config = ConfigDict(json_schema_extra=_require_every_field)


def form[T: BaseModel](output_type: type[T]) -> NativeOutput[T]:
    """Lock a reply to the type's schema while the model writes it.

    In the default (tool) mode nothing enforces the schema: local models send a nested
    form as quoted text, or call a tool named after a value in it.

    The schema is also written into the prompt. The lock alone doesn't show the model the
    field descriptions.
    """
    return NativeOutput(output_type, template=_SCHEMA_PROMPT)


def reply_format(output_type: type[BaseModel]) -> dict[str, Any]:
    """The same lock as `form`, for calls made without Pydantic AI."""
    return {
        "type": "json_schema",
        "json_schema": {
            "name": output_type.__name__,
            "schema": output_type.model_json_schema(),
            "strict": True,
        },
    }


class TypedPrompt[T: BaseModel]:
    """A system prompt bound to the type it must return."""

    def __init__(
        self,
        client: LiteLLMClient,
        system_prompt: str,
        output_type: type[T],
        model_name: str = LOCAL_MODEL,
    ) -> None:
        self._agent = Agent(
            model=chat_model(client, model_name),
            output_type=NativeOutput(output_type),  # its prompts describe the fields
            system_prompt=system_prompt,
            output_retries=_OUTPUT_RETRIES,
        )

    async def run(self, text: str, usage: RunUsage | None = None) -> T:
        result = await self._agent.run(text, usage=usage)
        return result.output
