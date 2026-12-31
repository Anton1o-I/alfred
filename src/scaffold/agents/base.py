"""Agent base class — interface every concrete agent implements.

Generic infrastructure: the AgentBase abstract class, AgentContext for
request-scoped runtime data, and the AgentResult shape returned to the
orchestrator. Concrete agents live in the agent system on top (e.g.
alfred.agents.{calendar, curator, tasks}).
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

import structlog
from pydantic import BaseModel, Field

from scaffold.core.models import TokenUsage

log = structlog.get_logger()


class AgentResult(BaseModel):
    """Structured result from an agent execution."""

    message: str
    data: dict[str, Any] = {}
    usage: TokenUsage = Field(default_factory=TokenUsage)


@dataclass
class AgentContext:
    """Runtime context available to agent tools during execution."""

    user_id: str | None = None
    request_id: str = ""
    source: str = "cli"
    latest_message: str = ""  # newest message without earlier turns; "" if not supplied
    conversation_id: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class AgentHelp:
    """What an agent tells people about itself. Examples must really work."""

    title: str
    summary: str
    examples: tuple[str, ...] = ()  # the few to show first
    more_examples: tuple[str, ...] = ()
    not_yet: str = ""  # what people may expect but can't do


class AgentBase(ABC):
    """Base class for all agents.

    Concrete agents are typically thin wrappers around a `pydantic_ai.Agent`
    that adapt its result into AgentResult. The LangGraph orchestrator handles
    routing, budget gating, audit logging, and lifecycle.
    """

    name: str
    description: str
    model: str = "local-default"  # LiteLLM model alias
    help_info: AgentHelp | None = None

    @abstractmethod
    async def run(
        self, message: str, context: AgentContext
    ) -> AgentResult:
        """Execute the agent's primary task."""
