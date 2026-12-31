"""Turn ordering, disconnects and failures in the chat turn runner."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from alfred.chat.session import SessionStore
from alfred.chat.turns import ChatEventType, TurnRunner
from scaffold.core.constants import AgentStatus
from scaffold.core.models import AgentRequest, AgentResponse
from scaffold.orchestrator.progress import ProgressEvent


class _GatedOrchestrator:
    """Reports one step, then waits for `gate` before replying."""

    def __init__(self) -> None:
        self.gate = asyncio.Event()
        self.prompts: list[str] = []

    async def handle(self, request: AgentRequest, on_progress=None) -> AgentResponse:
        self.prompts.append(request.user_message)
        if on_progress:
            on_progress(ProgressEvent(node="classify_intent", agent="", nested=False))
            on_progress(ProgressEvent(node="not_worth_showing", agent="", nested=False))
        await self.gate.wait()
        return AgentResponse(
            request_id=request.request_id,
            agent_name="tasks",
            status=AgentStatus.SUCCESS,
            message=f"reply {len(self.prompts)}",
        )


class _FailingOrchestrator:
    async def handle(self, request: AgentRequest, on_progress=None) -> AgentResponse:
        raise RuntimeError(f"failed on: {request.user_message}")


def _runner(orchestrator: object) -> tuple[TurnRunner, SessionStore]:
    store = SessionStore()
    return TurnRunner(SimpleNamespace(orchestrator=orchestrator), store), store


@pytest.mark.asyncio
async def test_stream_yields_progress_before_the_reply_is_ready() -> None:
    orchestrator = _GatedOrchestrator()
    runner, _ = _runner(orchestrator)
    stream = runner.stream("s1", "hi")
    first = await asyncio.wait_for(anext(stream), 1)
    assert first.type is ChatEventType.PROGRESS
    orchestrator.gate.set()
    rest = [e async for e in stream]
    assert [(e.type, e.text) for e in rest] == [(ChatEventType.REPLY, "reply 1")]


@pytest.mark.asyncio
async def test_disconnect_does_not_abandon_the_turn() -> None:
    orchestrator = _GatedOrchestrator()
    runner, store = _runner(orchestrator)
    stream = runner.stream("s1", "add a chore")
    await anext(stream)
    await stream.aclose()  # browser went away
    orchestrator.gate.set()
    await asyncio.gather(*runner._running)
    turns = (await store.get_or_create("s1")).turns
    assert [t.content for t in turns] == ["add a chore", "reply 1"]


@pytest.mark.asyncio
async def test_turns_in_one_session_run_in_order() -> None:
    orchestrator = _GatedOrchestrator()
    runner, _ = _runner(orchestrator)
    first = asyncio.create_task(runner.run("s1", "first"))
    second = asyncio.create_task(runner.run("s1", "second"))
    await asyncio.sleep(0.01)
    assert len(orchestrator.prompts) == 1
    orchestrator.gate.set()
    await asyncio.gather(first, second)
    assert "reply 1" in orchestrator.prompts[1]


@pytest.mark.asyncio
async def test_failure_is_reported_without_leaking_or_recording_it() -> None:
    runner, store = _runner(_FailingOrchestrator())
    events = [e async for e in runner.stream("s1", "private words")]
    assert [e.type for e in events] == [ChatEventType.ERROR]
    assert "private words" not in events[0].text
    assert (await store.get_or_create("s1")).turns == []
