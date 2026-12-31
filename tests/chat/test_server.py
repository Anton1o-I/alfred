"""Tests for the chat HTTP surface: auth gating and session continuity.

Mirrors tests/http/test_routine_api.py's pattern — FastAPI's TestClient
against a stub App that only carries what create_chat_app touches
(`app.orchestrator`), not the full wired App.
"""

from __future__ import annotations

import base64
import json
from dataclasses import dataclass, field

import pytest
from fastapi.testclient import TestClient

from alfred.agents.help.agent import HelpAgent
from alfred.chat.server import create_chat_app
from scaffold.agents.base import AgentBase, AgentContext, AgentHelp, AgentResult
from scaffold.agents.registry import AgentRegistry
from scaffold.core.constants import AgentStatus, RequestSource
from scaffold.core.models import AgentRequest, AgentResponse


@dataclass
class _StubOrchestrator:
    """Echoes back the prompt it received so tests can inspect exactly
    what the chat server composed and sent — this is the whole point of
    these tests, not just "did it return 200"."""

    received: list[AgentRequest] = field(default_factory=list)

    async def handle(self, request: AgentRequest, on_progress=None) -> AgentResponse:
        self.received.append(request)
        return AgentResponse(
            request_id=request.request_id,
            agent_name="calendar",
            status=AgentStatus.SUCCESS,
            message=f"echo: {request.user_message}",
        )


@dataclass
class _StubApp:
    orchestrator: _StubOrchestrator
    agent_registry: AgentRegistry = field(default_factory=AgentRegistry)


def _basic_auth_header(username: str, password: str) -> dict[str, str]:
    token = base64.b64encode(f"{username}:{password}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


@pytest.fixture
def orchestrator() -> _StubOrchestrator:
    return _StubOrchestrator()


@pytest.fixture
def client(orchestrator: _StubOrchestrator) -> TestClient:
    app = create_chat_app(_StubApp(orchestrator=orchestrator), username="ant", password="s3cret")
    return TestClient(app, raise_server_exceptions=False)


def test_create_app_requires_username_and_password() -> None:
    with pytest.raises(ValueError, match="username/password"):
        create_chat_app(_StubApp(orchestrator=_StubOrchestrator()), username="", password="x")


def test_healthz_requires_no_auth(client: TestClient) -> None:
    r = client.get("/healthz")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"


def test_index_requires_auth(client: TestClient) -> None:
    assert client.get("/").status_code == 401
    assert client.get("/", headers=_basic_auth_header("ant", "wrong")).status_code == 401


def test_index_with_correct_auth(client: TestClient) -> None:
    r = client.get("/", headers=_basic_auth_header("ant", "s3cret"))
    assert r.status_code == 200
    assert "Alfred" in r.text


def test_chat_requires_auth(client: TestClient) -> None:
    r = client.post("/api/chat", json={"session_id": "s1", "message": "hi"})
    assert r.status_code == 401


def test_chat_empty_message_rejected(client: TestClient) -> None:
    r = client.post(
        "/api/chat",
        headers=_basic_auth_header("ant", "s3cret"),
        json={"session_id": "s1", "message": "   "},
    )
    assert r.status_code == 400


def test_chat_round_trip_uses_chat_source(
    client: TestClient, orchestrator: _StubOrchestrator
) -> None:
    r = client.post(
        "/api/chat",
        headers=_basic_auth_header("ant", "s3cret"),
        json={"session_id": "s1", "message": "add a chore to walk the dog"},
    )
    assert r.status_code == 200
    assert r.json()["reply"] == "echo: add a chore to walk the dog"
    assert orchestrator.received[-1].source == RequestSource.CHAT
    assert orchestrator.received[-1].conversation_id == "s1"
    assert orchestrator.received[-1].latest_message == "add a chore to walk the dog"


def test_second_message_in_same_session_includes_prior_turns(
    client: TestClient, orchestrator: _StubOrchestrator
) -> None:
    client.post(
        "/api/chat",
        headers=_basic_auth_header("ant", "s3cret"),
        json={"session_id": "s1", "message": "add a dentist appointment"},
    )
    client.post(
        "/api/chat",
        headers=_basic_auth_header("ant", "s3cret"),
        json={"session_id": "s1", "message": "Tuesday at 3pm"},
    )
    assert [r.previous_agent for r in orchestrator.received] == [None, "calendar"]
    second_prompt = orchestrator.received[-1].user_message
    assert "add a dentist appointment" in second_prompt
    assert "echo: add a dentist appointment" in second_prompt  # the prior assistant reply
    assert second_prompt.strip().endswith("User: Tuesday at 3pm")


def test_different_session_id_has_no_prior_context(
    client: TestClient, orchestrator: _StubOrchestrator
) -> None:
    client.post(
        "/api/chat",
        headers=_basic_auth_header("ant", "s3cret"),
        json={"session_id": "s1", "message": "add a dentist appointment"},
    )
    client.post(
        "/api/chat",
        headers=_basic_auth_header("ant", "s3cret"),
        json={"session_id": "s2", "message": "Tuesday at 3pm"},
    )
    second_prompt = orchestrator.received[-1].user_message
    assert second_prompt == "Tuesday at 3pm"  # no history folded in — different session


def test_non_ascii_credentials_are_rejected_not_a_500(client: TestClient) -> None:
    assert client.get("/", headers=_basic_auth_header("ant", "señor")).status_code == 401


def test_oversized_message_rejected(client: TestClient) -> None:
    r = client.post(
        "/api/chat",
        headers=_basic_auth_header("ant", "s3cret"),
        json={"session_id": "s1", "message": "x" * 8_001},
    )
    assert r.status_code == 422


def test_stream_requires_auth(client: TestClient) -> None:
    r = client.post("/api/chat/stream", json={"session_id": "s1", "message": "hi"})
    assert r.status_code == 401


def test_stream_empty_message_rejected(client: TestClient) -> None:
    r = client.post(
        "/api/chat/stream",
        headers=_basic_auth_header("ant", "s3cret"),
        json={"session_id": "s1", "message": "  "},
    )
    assert r.status_code == 400


def test_stream_sends_reply_as_sse(client: TestClient) -> None:
    r = client.post(
        "/api/chat/stream",
        headers=_basic_auth_header("ant", "s3cret"),
        json={"session_id": "s1", "message": "line one\n\nline two"},
    )
    assert r.headers["content-type"].startswith("text/event-stream")
    # The blank line in the reply must not split the SSE frame.
    frames = r.text.strip().split("\n\n")
    assert len(frames) == 1
    event = json.loads(frames[0].removeprefix("data: "))
    assert event == {"type": "reply", "text": "echo: line one\n\nline two"}


def test_help_requires_auth_and_lists_only_agents_with_help() -> None:
    app = _StubApp(orchestrator=_StubOrchestrator())
    app.agent_registry.register(HelpAgent(app.agent_registry, None))  # has no help of its own
    app.agent_registry.register(_ChoresAgent())
    client = TestClient(create_chat_app(app, username="ant", password="s3cret"))
    assert client.get("/api/help").status_code == 401
    topics = client.get("/api/help", headers=_basic_auth_header("ant", "s3cret")).json()
    assert [t["title"] for t in topics] == ["Chores"]
    assert topics[0]["examples"] == ["What chores are open?"]


class _ChoresAgent(AgentBase):
    name = "tasks"
    description = "chores"
    help_info = AgentHelp("Chores", "Keeps track.", ("What chores are open?",))

    async def run(self, message: str, context: AgentContext) -> AgentResult:  # noqa: ARG002
        return AgentResult(message="")
