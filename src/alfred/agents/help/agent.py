"""Answers "what can you do?" from what each registered agent says about itself.

The model only picks which area was asked about. The words come from the
agents, so the answer never promises something that isn't there.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

import structlog

from scaffold.agents.base import AgentBase, AgentContext, AgentHelp, AgentResult

if TYPE_CHECKING:
    from scaffold.agents.registry import AgentRegistry
    from scaffold.routing.clients import LiteLLMClient

log = structlog.get_logger()

_INTRO = "Here's what I can do. Type any of these, in your own words."
_MAX_TOKENS = 30
_PICK_AREA = (
    "Someone asked an assistant what it can do. Decide whether they asked about one area or "
    "about the assistant in general.\n\nAreas:\n{areas}\n\n"
    "Respond with ONLY the area's name from the list, or ONLY the word: general"
)


def help_topics(registry: AgentRegistry) -> list[AgentHelp]:
    """What each agent says about itself, areas with something to try first."""
    infos = [a.help_info for a in registry.list_all() if a.help_info is not None]
    return sorted(infos, key=lambda info: not info.examples)


class HelpAgent(AgentBase):
    name = "help"
    description = (
        "Questions about the assistant itself: what it can do, its features, or how to use it. "
        "Includes asking what it can do in one area, such as 'what can you do with recipes?' or "
        "'can you handle chores?'. Not requests to actually do something"
    )

    def __init__(self, registry: AgentRegistry, litellm_client: LiteLLMClient) -> None:
        self._registry = registry
        self._litellm = litellm_client

    async def run(self, message: str, context: AgentContext) -> AgentResult:
        topics = help_topics(self._registry)
        areas = "\n".join(f"- {t.title}: {t.summary}" for t in topics)
        try:
            response = await self._litellm.complete(
                messages=[{"role": "user", "content": context.latest_message or message}],
                model=self.model,
                system=_PICK_AREA.format(areas=areas),
                max_tokens=_MAX_TOKENS,
            )
        except Exception as e:  # noqa: BLE001 — the general answer needs no model
            log.warning("help_area_failed", error_type=type(e).__name__)
            return AgentResult(message=describe_all(topics))
        picked = response.content.strip().strip(".").lower()
        topic = next((t for t in topics if t.title.lower() == picked), None)
        text = describe_one(topic) if topic else describe_all(topics)
        return AgentResult(message=text, usage=response.usage)


def describe_all(topics: Sequence[AgentHelp]) -> str:
    return "\n\n".join([_INTRO, *(_section(t, t.examples) for t in topics)])


def describe_one(topic: AgentHelp) -> str:
    return _section(topic, (*topic.examples, *topic.more_examples))


def _section(topic: AgentHelp, examples: Sequence[str]) -> str:
    lines = [topic.title, topic.summary, *(f'• "{e}"' for e in examples)]
    if topic.not_yet:
        lines.append(f"Not yet: {topic.not_yet}.")
    return "\n".join(lines)
