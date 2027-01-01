"""Forms the local model fills in: locked to their schema, and tidied where it is sloppy."""

from __future__ import annotations

import pytest
from pydantic_ai import NativeOutput

from alfred.agents.calendar.schemas import EventDraft, UpdateEventDraft
from alfred.agents.calendar.specialists import make_specialist
from scaffold.routing.clients import LiteLLMClient
from scaffold.routing.typed_models import reply_format


def test_replies_are_locked_to_the_schema() -> None:
    client = LiteLLMClient(base_url="http://localhost:1", api_key="unused")
    agent = make_specialist(client, "local-default", UpdateEventDraft)
    assert isinstance(agent.output_type, NativeOutput)
    assert reply_format(EventDraft)["json_schema"]["schema"]["title"] == "EventDraft"


@pytest.mark.parametrize(
    ("written", "kept"),
    [
        ("2026-05-25T12:00-05:00", "2026-05-25T12:00:00-05:00"),
        ("2026-05-25T12:00:00-05:00", "2026-05-25T12:00:00-05:00"),
        ("2026-05-25", "2026-05-25"),
        ("Tnoon", "Tnoon"),
    ],
)
def test_missing_seconds_are_added(written: str, kept: str) -> None:
    assert EventDraft(title="Lunch", start_iso=written).start_iso == kept
