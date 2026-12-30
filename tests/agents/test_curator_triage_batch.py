"""Unit tests for curator's batched triage index-mapping.

Batching moved triage from one LLM call per candidate to one call per
batch of items (see src/alfred/agents/curator/agent.py::_triage_batch),
to cut the Ollama round-trip count that was causing timeouts. The risk
introduced by batching is the index mapping: a malformed response must
degrade per-item, not drop the whole batch.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from alfred.agents.curator.agent import (
    BatchTriageDecision,
    TriageBatchOutput,
    _triage_batch,
)
from alfred.agents.curator.sources import CandidateItem


def _item(title: str) -> CandidateItem:
    return CandidateItem(
        title=title,
        url=f"https://example.com/{title}",
        summary="x" * 250,
        published=datetime.now(UTC),
        source_name="test-source",
    )


class _FakeUsage:
    def __init__(self) -> None:
        self.input_tokens = 10
        self.output_tokens = 5


class _FakeResult:
    def __init__(self, decisions: list[BatchTriageDecision]) -> None:
        self.output = TriageBatchOutput(decisions=decisions)

    def usage(self) -> _FakeUsage:
        return _FakeUsage()


class _FakeAgent:
    """Stands in for pydantic_ai.Agent — returns a pre-baked batch response."""

    def __init__(self, decisions: list[BatchTriageDecision]) -> None:
        self._decisions = decisions

    async def run(self, prompt: str) -> _FakeResult:
        return _FakeResult(self._decisions)


class _RaisingAgent:
    async def run(self, prompt: str) -> _FakeResult:
        raise RuntimeError("ollama timeout")


TOPICS = [{"id": "ai_agents", "name": "AI agents", "description": "agents", "weight": 1.2}]


@pytest.mark.asyncio
async def test_all_items_mapped_in_order() -> None:
    items = [_item("a"), _item("b"), _item("c")]
    agent = _FakeAgent(
        [
            BatchTriageDecision(index=0, topic_id="ai_agents", relevance=4.0, rationale="r0"),
            BatchTriageDecision(index=1, topic_id="ai_agents", relevance=2.0, rationale="r1"),
            BatchTriageDecision(index=2, topic_id="none", relevance=0.5, rationale="r2"),
        ]
    )
    results = await _triage_batch(agent, items, user_context={}, topics=TOPICS)
    assert [item.title for item, _ in results] == ["a", "b", "c"]
    assert [d.relevance for _, d in results] == [4.0, 2.0, 0.5]


@pytest.mark.asyncio
async def test_missing_index_degrades_to_none_without_dropping_others() -> None:
    items = [_item("a"), _item("b")]
    # Model only returned a decision for item 0 — item 1 is missing.
    agent = _FakeAgent(
        [BatchTriageDecision(index=0, topic_id="ai_agents", relevance=4.0, rationale="r0")]
    )
    results = await _triage_batch(agent, items, user_context={}, topics=TOPICS)
    assert len(results) == 2
    (item_a, decision_a), (item_b, decision_b) = results
    assert item_a.title == "a" and decision_a is not None
    assert item_b.title == "b" and decision_b is None


@pytest.mark.asyncio
async def test_out_of_range_and_duplicate_indices_ignored_for_extras() -> None:
    items = [_item("a"), _item("b")]
    agent = _FakeAgent(
        [
            BatchTriageDecision(index=0, topic_id="ai_agents", relevance=3.0, rationale="r0"),
            # Duplicate index 0 — dict construction keeps the last one.
            BatchTriageDecision(index=0, topic_id="ai_agents", relevance=5.0, rationale="dup"),
            # Out-of-range index — has no matching item, simply unused.
            BatchTriageDecision(index=7, topic_id="ai_agents", relevance=1.0, rationale="oob"),
        ]
    )
    results = await _triage_batch(agent, items, user_context={}, topics=TOPICS)
    assert len(results) == 2
    item_a, decision_a = results[0]
    assert decision_a is not None
    assert decision_a.relevance == 5.0  # last duplicate wins
    item_b, decision_b = results[1]
    assert decision_b is None  # item 1 never got a decision


@pytest.mark.asyncio
async def test_agent_exception_degrades_whole_batch_to_none() -> None:
    items = [_item("a"), _item("b")]
    results = await _triage_batch(_RaisingAgent(), items, user_context={}, topics=TOPICS)
    assert [d for _, d in results] == [None, None]
