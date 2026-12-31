"""Pydantic AI models that share the gateway client and its safeguards."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.openai import OpenAIProvider

if TYPE_CHECKING:
    from scaffold.routing.clients import LiteLLMClient


def chat_model(client: LiteLLMClient, model_name: str) -> OpenAIChatModel:
    return OpenAIChatModel(
        model_name=model_name, provider=OpenAIProvider(openai_client=client.openai)
    )
