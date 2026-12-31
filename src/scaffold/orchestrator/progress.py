"""Progress events emitted while the orchestrator graph runs.

Generic by design: an event names the graph node that started and the agent
it belongs to. Turning that into user-facing words is the caller's job,
because only the agent system knows what its nodes mean.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass


@dataclass(frozen=True)
class ProgressEvent:
    """A graph node has started running."""

    node: str
    agent: str  # "" until the router has picked one
    nested: bool  # True for a node inside the agent's own graph


ProgressCallback = Callable[[ProgressEvent], None]
