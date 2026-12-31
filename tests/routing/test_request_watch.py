"""The model client must not multiply retries, and must log trouble without logging text."""

from __future__ import annotations

import json
from collections.abc import Callable

import httpx
import openai
import pytest
from structlog.testing import capture_logs

from scaffold.routing.clients import LiteLLMClient
from scaffold.routing.request_watch import LARGE_REQUEST_TOKENS, estimate_tokens
from scaffold.routing.typed_models import chat_model

_SECRET = "zanzibar"
_OK = {
    "id": "1", "object": "chat.completion", "created": 0, "model": "m",
    "choices": [
        {"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "hi"}}
    ],
}


@pytest.fixture
def gateway(monkeypatch: pytest.MonkeyPatch) -> Callable[..., list[httpx.Request]]:
    """Answer every request with one canned response and record what was sent."""

    def answer_with(status: int, body: dict, headers: dict | None = None) -> list[httpx.Request]:
        sent: list[httpx.Request] = []

        async def respond(_self: object, request: httpx.Request) -> httpx.Response:
            sent.append(request)
            return httpx.Response(status, json=body, headers=headers, request=request)

        monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", respond)
        return sent

    return answer_with


async def _ask(text: str) -> None:
    client = LiteLLMClient(base_url="http://localhost:1", api_key="unused")
    try:
        await client.complete([{"role": "user", "content": text}], model="cloud-default")
    finally:
        await client.close()


async def test_a_rate_limit_is_tried_once_and_logged(gateway: Callable) -> None:
    sent = gateway(429, {"error": {"message": _SECRET}}, {"retry-after": "7"})
    with capture_logs() as logs, pytest.raises(openai.RateLimitError):
        await _ask(_SECRET)
    assert len(sent) == 1
    [entry] = [e for e in logs if e["event"] == "rate_limited"]
    assert (entry["model"], entry["status"], entry["retry_after"]) == ("cloud-default", 429, "7")
    assert _SECRET not in json.dumps(logs)


async def test_a_rate_limit_wrapped_in_a_500_is_still_logged(gateway: Callable) -> None:
    gateway(500, {"error": {"message": "AnthropicException: rate_limit_error"}})
    with capture_logs() as logs, pytest.raises(openai.InternalServerError):
        await _ask("hello")
    assert [e["status"] for e in logs if e["event"] == "rate_limited"] == [500]


async def test_an_ordinary_error_is_not_called_a_rate_limit(gateway: Callable) -> None:
    gateway(500, {"error": {"message": "boom"}})
    with capture_logs() as logs, pytest.raises(openai.InternalServerError):
        await _ask("hello")
    assert not [e for e in logs if e["event"] == "rate_limited"]


async def test_large_requests_warn_but_still_go_out(gateway: Callable) -> None:
    sent = gateway(200, _OK)
    with capture_logs() as logs:
        await _ask("hello")
        await _ask(_SECRET * LARGE_REQUEST_TOKENS)
    assert len(sent) == 2
    [entry] = [e for e in logs if e["event"] == "llm_request_large"]
    assert entry["estimated_input_tokens"] > LARGE_REQUEST_TOKENS
    assert _SECRET not in json.dumps(logs)


def test_typed_models_share_the_guarded_client() -> None:
    client = LiteLLMClient(base_url="http://localhost:1", api_key="unused")
    assert chat_model(client, "local-default").client is client.openai
    assert client.openai.max_retries == 0


def test_estimate_tokens() -> None:
    assert estimate_tokens(b"x" * 400) == 100
