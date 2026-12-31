"""Meals agent: wraps the workflow for the orchestrator."""

from __future__ import annotations

from typing import TYPE_CHECKING

import structlog
from opentelemetry import trace
from pydantic_ai.usage import RunUsage

from alfred.agents.meals import replies
from alfred.agents.meals.household import HouseholdRules, MealsConfig
from alfred.agents.meals.interpret import RecipeInterpreter
from alfred.agents.meals.llm import MODEL_NAME
from alfred.agents.meals.mcp_server import create_meals_server
from alfred.agents.meals.outcomes import Outcome
from alfred.agents.meals.recipes import DraftStore
from alfred.agents.meals.workflow import build_meals_graph
from scaffold.agents.base import AgentBase, AgentContext, AgentResult
from scaffold.core.models import TokenUsage

if TYPE_CHECKING:
    from scaffold.routing.clients import LiteLLMClient
    from scaffold.storage.database import Database

_tracer = trace.get_tracer("alfred.meals.agent")
log = structlog.get_logger()

# Callers without a conversation (the CLI) share one waiting recipe.
_NO_CONVERSATION = "default"


class MealsAgent(AgentBase):
    name = "meals"
    description = (
        "Recipes, cooking, favorite dishes, food allergies, serving sizes, and the household "
        "shopping list: anything we need, are out of, are running low on, or just bought, "
        "including groceries, coffee and cleaning supplies"
    )
    model = MODEL_NAME

    def __init__(self, db: Database, litellm_client: LiteLLMClient, config: MealsConfig) -> None:
        self._graph = build_meals_graph(
            client=litellm_client,
            server=create_meals_server(db, litellm_client, config),
            drafts=DraftStore(db),
            interpreter=RecipeInterpreter(litellm_client, HouseholdRules(db, config)),
        )

    async def run(self, message: str, context: AgentContext) -> AgentResult:
        # Counts the workflow's own model calls. Reading a recipe happens
        # inside an MCP tool, whose usage isn't reported back.
        usage = RunUsage()
        with _tracer.start_as_current_span("meals.workflow") as span:
            span.set_attribute("openinference.span.kind", "AGENT")
            span.set_attribute("alfred.agent", self.name)
            try:
                state = await self._graph.ainvoke(
                    {
                        "message": message,
                        "latest": context.latest_message or message,
                        "conversation_id": context.conversation_id or _NO_CONVERSATION,
                        "usage": usage,
                    }
                )
                reply, outcome = state["reply"], state["outcome"]
            except Exception as e:  # noqa: BLE001 — the user gets a plain apology instead
                # Type only: the text can quote the user's message.
                log.error("meals_failed", error_type=type(e).__name__)
                span.set_attribute("alfred.error_type", type(e).__name__)
                reply, outcome = replies.FAILED, Outcome.ERROR
            span.set_attribute("alfred.outcome", outcome)
        return AgentResult(
            message=reply,
            data={"model": MODEL_NAME, "outcome": outcome},
            usage=TokenUsage(
                provider="litellm",
                model=MODEL_NAME,
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
            ),
        )
