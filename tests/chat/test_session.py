"""Unit tests for the in-memory chat session store and prompt composition."""

from __future__ import annotations

from datetime import timedelta

import pytest

from alfred.chat.session import ChatSession, ChatTurn, SessionStore, compose_prompt


@pytest.mark.asyncio
async def test_get_or_create_returns_same_session_on_repeat_calls() -> None:
    store = SessionStore()
    a = await store.get_or_create("s1")
    b = await store.get_or_create("s1")
    assert a is b


@pytest.mark.asyncio
async def test_append_persists_turns_within_the_store() -> None:
    store = SessionStore()
    await store.append("s1", "user", "add a chore")
    await store.append("s1", "assistant", "done")
    session = await store.get_or_create("s1")
    assert [t.content for t in session.turns] == ["add a chore", "done"]
    assert [t.role for t in session.turns] == ["user", "assistant"]


@pytest.mark.asyncio
async def test_two_session_ids_never_share_turns() -> None:
    store = SessionStore()
    await store.append("s1", "user", "about s1")
    await store.append("s2", "user", "about s2")
    s1 = await store.get_or_create("s1")
    s2 = await store.get_or_create("s2")
    assert [t.content for t in s1.turns] == ["about s1"]
    assert [t.content for t in s2.turns] == ["about s2"]


@pytest.mark.asyncio
async def test_idle_session_is_evicted() -> None:
    store = SessionStore(idle_timeout=timedelta(milliseconds=1))
    await store.append("stale", "user", "hello")
    import asyncio

    await asyncio.sleep(0.01)
    # Accessing any session triggers the lazy sweep.
    fresh = await store.get_or_create("stale")
    assert fresh.turns == []  # a brand-new session, not the one with "hello"


def test_compose_prompt_with_no_history_is_just_the_message() -> None:
    session = ChatSession(session_id="s1")
    assert compose_prompt(session, "hello") == "hello"


def test_compose_prompt_includes_prior_turns_in_order() -> None:
    session = ChatSession(
        session_id="s1",
        turns=[
            ChatTurn(role="user", content="add a dentist appointment"),
            ChatTurn(role="assistant", content="What day and time?"),
        ],
    )
    composed = compose_prompt(session, "Tuesday at 3pm")
    assert "User: add a dentist appointment" in composed
    assert "Alfred: What day and time?" in composed
    assert composed.index("add a dentist appointment") < composed.index("What day and time?")
    assert composed.strip().endswith("User: Tuesday at 3pm")


def test_compose_prompt_truncates_to_max_turns() -> None:
    turns = [ChatTurn(role="user", content=f"turn {i}") for i in range(20)]
    session = ChatSession(session_id="s1", turns=turns)
    composed = compose_prompt(session, "new message", max_turns=3)
    assert "turn 17" in composed
    assert "turn 18" in composed
    assert "turn 19" in composed
    assert "turn 16" not in composed


@pytest.mark.asyncio
async def test_active_session_count_reflects_created_sessions() -> None:
    store = SessionStore()
    await store.get_or_create("s1")
    await store.get_or_create("s2")
    assert store.active_session_count() == 2


def test_compose_prompt_drops_oldest_turns_over_char_budget() -> None:
    turns = [ChatTurn(role="user", content=f"{i}" * 100) for i in range(5)]
    session = ChatSession(session_id="s1", turns=turns)
    composed = compose_prompt(session, "new message", max_history_chars=250)
    assert "2" * 100 not in composed
    assert "3" * 100 in composed
    assert "4" * 100 in composed
