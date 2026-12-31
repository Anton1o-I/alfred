"""Runs one chat turn: compose the prompt, call the orchestrator, save the exchange.

Kept apart from the HTTP layer so turn ordering and disconnect behaviour can
be tested without a server.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from enum import StrEnum
from typing import TYPE_CHECKING

import structlog
from pydantic import BaseModel

from alfred.chat.formatting import for_chat
from alfred.chat.progress import describe
from alfred.chat.session import SessionStore, compose_prompt
from scaffold.core.constants import RequestSource
from scaffold.core.models import AgentRequest
from scaffold.orchestrator.progress import ProgressCallback, ProgressEvent

if TYPE_CHECKING:
    from alfred.app import App

log = structlog.get_logger()

_FAILURE_TEXT = "Something went wrong on my end. Please try that again."


class ChatEventType(StrEnum):
    PROGRESS = "progress"
    REPLY = "reply"
    ERROR = "error"


class ChatEvent(BaseModel):
    type: ChatEventType
    text: str


class TurnRunner:
    def __init__(self, app: App, store: SessionStore) -> None:
        self._app = app
        self._store = store
        # The event loop only keeps weak references to tasks.
        self._running: set[asyncio.Task[None]] = set()

    async def run(
        self,
        session_id: str,
        message: str,
        on_progress: ProgressCallback | None = None,
    ) -> str:
        """Run a turn to completion and return the reply.

        Turns in one session run one at a time, so a quick follow-up always
        sees the reply before it.
        """
        session = await self._store.get_or_create(session_id)
        async with session.turn_lock:
            request = AgentRequest(
                user_message=compose_prompt(session, message),
                latest_message=message,
                previous_agent=session.last_agent,
                source=RequestSource.CHAT,
                conversation_id=session_id,
            )
            log.info("chat_message_received", session_id=session_id[:8])
            response = await self._app.orchestrator.handle(request, on_progress=on_progress)
            session.last_agent = response.agent_name or session.last_agent
            reply = for_chat(response.message)
            # Store the raw exchange; the prompt is composed fresh each turn.
            await self._store.append(session_id, "user", message)
            await self._store.append(session_id, "assistant", reply)
            return reply

    async def stream(self, session_id: str, message: str) -> AsyncIterator[ChatEvent]:
        """Run a turn, yielding progress events and then a reply or an error.

        The turn runs in its own task. If the browser disconnects, a
        half-finished calendar or chore write still completes and is recorded
        in the session.
        """
        queue: asyncio.Queue[ChatEvent] = asyncio.Queue()

        def on_progress(event: ProgressEvent) -> None:
            text = describe(event)
            if text is not None:
                queue.put_nowait(ChatEvent(type=ChatEventType.PROGRESS, text=text))

        async def work() -> None:
            try:
                reply = await self.run(session_id, message, on_progress)
                queue.put_nowait(ChatEvent(type=ChatEventType.REPLY, text=reply))
            except Exception as e:  # noqa: BLE001 — report any failure to the browser
                # Type only: exception text can quote the user's message.
                log.error("chat_turn_failed", error_type=type(e).__name__)
                queue.put_nowait(ChatEvent(type=ChatEventType.ERROR, text=_FAILURE_TEXT))

        task = asyncio.create_task(work())
        self._running.add(task)
        task.add_done_callback(self._running.discard)

        while True:
            event = await queue.get()
            yield event
            if event.type is not ChatEventType.PROGRESS:
                return
