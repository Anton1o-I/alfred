"""The typed call shared by the agents."""

from __future__ import annotations

from pydantic_ai import NativeOutput

from scaffold.routing import typed_models
from scaffold.routing.clients import LiteLLMClient
from scaffold.routing.typed_models import LOCAL_MODEL, ModelReply, TypedPrompt


class Answer(ModelReply):
    name: str
    note: str | None = None


def test_optional_fields_are_still_required_of_the_model() -> None:
    assert Answer.model_json_schema()["required"] == ["name", "note"]
    assert Answer(name="x").note is None


def test_typed_prompt_constrains_the_reply_and_defaults_to_local(monkeypatch) -> None:
    built: list[dict] = []
    monkeypatch.setattr(typed_models, "Agent", lambda **kwargs: built.append(kwargs))
    client = LiteLLMClient(base_url="http://localhost:1", api_key="unused")
    TypedPrompt(client, "Be brief.", Answer)
    TypedPrompt(client, "Be brief.", Answer, model_name="other")
    assert isinstance(built[0]["output_type"], NativeOutput)
    assert built[0]["system_prompt"] == "Be brief."
    assert [b["model"].model_name for b in built] == [LOCAL_MODEL, "other"]
