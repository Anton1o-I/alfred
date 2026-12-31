"""In-memory chat session state — never written to disk.

A session exists only as long as the browser tab does: the client
generates a fresh `session_id` on page load (no localStorage), and this
store evicts anything idle past `idle_timeout`. There is deliberately no
database, file, or log sink holding conversation content here — once a
session ends, nothing about it is retrievable.

`compose_prompt` is kept as a pure function (no FastAPI, no orchestrator)
so the history-folding logic is unit-testable on its own.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Literal

Role = Literal["user", "assistant"]


@dataclass
class ChatTurn:
    role: Role
    content: str


@dataclass
class ChatSession:
    session_id: str
    turns: list[ChatTurn] = field(default_factory=list)
    last_active: datetime = field(default_factory=lambda: datetime.now(UTC))
    last_agent: str | None = None
    turn_lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class SessionStore:
    """Session_id -> ChatSession, with lazy idle eviction.

    Eviction happens on access rather than via a background task — a
    periodic sweeper would just be one more thing competing with the
    request loop for no benefit at this scale (a handful of sessions,
    at most a few dozen turns each).
    """

    def __init__(self, idle_timeout: timedelta = timedelta(minutes=30)) -> None:
        self._sessions: dict[str, ChatSession] = {}
        self._idle_timeout = idle_timeout
        self._lock = asyncio.Lock()

    async def get_or_create(self, session_id: str) -> ChatSession:
        async with self._lock:
            self._evict_expired_locked()
            session = self._sessions.get(session_id)
            if session is None:
                session = ChatSession(session_id=session_id)
                self._sessions[session_id] = session
            return session

    async def append(self, session_id: str, role: Role, content: str) -> None:
        async with self._lock:
            session = self._sessions.get(session_id)
            if session is None:
                session = ChatSession(session_id=session_id)
                self._sessions[session_id] = session
            session.turns.append(ChatTurn(role=role, content=content))
            session.last_active = datetime.now(UTC)

    def _evict_expired_locked(self) -> None:
        """Caller must hold self._lock."""
        now = datetime.now(UTC)
        expired = [
            sid
            for sid, s in self._sessions.items()
            if now - s.last_active > self._idle_timeout and not s.turn_lock.locked()
        ]
        for sid in expired:
            del self._sessions[sid]

    def active_session_count(self) -> int:
        """For /healthz — not a precise count (eviction is lazy), but close enough."""
        return len(self._sessions)


def compose_prompt(
    session: ChatSession,
    new_message: str,
    max_turns: int = 12,
    max_history_chars: int = 12_000,
) -> str:
    """Fold a session's recent turns + the new message into one text blob.

    Shaped as plain conversational text — calendar/tasks agents already
    take a single string as their only input (the `email_body` field);
    this function is what lets them resolve "the 3pm one" or "yes"
    against what was just said, with zero changes to those agents.

    `max_turns` bounds prompt growth within a long-running session —
    without it, a chatty session would grow its input tokens (and cost,
    and eventually context-window risk) without limit. `max_history_chars`
    covers long replies: the local model has an 8k-token window, and
    overflowing it would cut off the instructions.
    """
    recent = session.turns[-max_turns:] if max_turns > 0 else session.turns
    while recent and sum(len(t.content) for t in recent) > max_history_chars:
        recent = recent[1:]
    if not recent:
        return new_message

    lines = ["[Conversation so far]"]
    for turn in recent:
        speaker = "User" if turn.role == "user" else "Alfred"
        lines.append(f"{speaker}: {turn.content}")
    lines.append("")
    lines.append("[New message]")
    lines.append(f"User: {new_message}")
    return "\n".join(lines)
