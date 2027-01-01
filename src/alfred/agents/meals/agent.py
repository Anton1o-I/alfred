"""Meals agent: runs one turn of the graph and puts the reply together."""

from __future__ import annotations

import re
from collections.abc import Collection
from typing import TYPE_CHECKING

import structlog
from opentelemetry import trace
from pydantic_ai.usage import RunUsage

from alfred.agents.meals import replies
from alfred.agents.meals.graph import build_meals_graph
from alfred.agents.meals.household import HouseholdRules, MealsConfig
from alfred.agents.meals.interpret import MEALS_MODEL, RecipeInterpreter
from alfred.agents.meals.outcomes import Outcome
from alfred.agents.meals.page_recipe import links_in, read_recipe_page
from alfred.agents.meals.recipes import DraftStore, RecipeBook
from alfred.agents.meals.shopping import ShoppingList
from alfred.agents.meals.toolbox import MealsTools, ReadPage
from alfred.agents.meals.turn import Conversations, Turn
from scaffold.agents.base import AgentBase, AgentContext, AgentHelp, AgentResult
from scaffold.core.models import TokenUsage
from scaffold.tools.action_log import NOT_DONE, ActionKind, ActionLog, ActionStatus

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
    model = MEALS_MODEL
    help_info = AgentHelp(
        title="Recipes and shopping",
        summary="Save recipes from a link or typed loosely, size them for a crowd, and run the "
        "shopping list.",
        examples=(
            "Save the recipe from this link: https://...",
            "Save this recipe: 2 lbs chicken thighs, a glug of oil, some cumin. Sear and serve",
            "Add milk and eggs to the shopping list",
        ),
        more_examples=(
            "What do we need to buy?",
            "Show me all my recipes",
            "Make the tacos for a party of 12",
            "Add the tacos to the shopping list",
            "Sam is allergic to walnuts",
        ),
        not_yet="weekly meal plans, recipe photos, and emailing recipes",
    )

    def __init__(
        self,
        db: Database,
        litellm_client: LiteLLMClient,
        config: MealsConfig,
        allowed_tools: Collection[str],
        read_page: ReadPage = read_recipe_page,
    ) -> None:
        self._db = db
        self._drafts = DraftStore(db)
        self._conversations = Conversations()
        rules, book = HouseholdRules(db, config), RecipeBook(db)
        tools = MealsTools(
            book=book,
            drafts=self._drafts,
            rules=rules,
            shopping=ShoppingList(db, rules),
            interpreter=RecipeInterpreter(litellm_client, rules),
            read_page=read_page,
        )
        self._graph = build_meals_graph(litellm_client, tools, allowed_tools, book)

    async def run(self, message: str, context: AgentContext) -> AgentResult:
        # Counts the agent's own model calls. Reading a recipe's ingredients
        # happens inside a tool, whose usage isn't reported back.
        usage = RunUsage()
        with _tracer.start_as_current_span("meals.turn") as span:
            span.set_attribute("openinference.span.kind", "AGENT")
            span.set_attribute("alfred.agent", self.name)
            try:
                turn = await self._start_turn(context.latest_message or message, context)
                state = await self._graph.ainvoke(
                    {"turn": turn, "message": message, "usage": usage}
                )
                reply = _with_shown(state["reply"], turn)
                outcome = _outcome(turn, stopped=state.get("stopped", False))
            except Exception as e:  # noqa: BLE001 — the user gets a plain apology instead
                # Type only: the text can quote the user's message.
                log.error("meals_failed", error_type=type(e).__name__)
                span.set_attribute("alfred.error_type", type(e).__name__)
                reply, outcome = replies.FAILED, Outcome.ERROR
            span.set_attribute("alfred.outcome", outcome)
        return AgentResult(
            message=reply,
            data={"model": MEALS_MODEL, "outcome": outcome},
            usage=TokenUsage(
                provider="litellm",
                model=MEALS_MODEL,
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
            ),
        )

    async def _start_turn(self, latest: str, context: AgentContext) -> Turn:
        conversation = self._conversations.get(context.conversation_id or _NO_CONVERSATION)
        conversation.links.update(links_in(latest))
        actions = ActionLog(self._db, self.name, context.request_id, conversation.id)
        await actions.delete_old()
        draft = await self._drafts.get(conversation.id)
        return Turn(conversation, latest, actions, draft_before=draft)


def _bare_title(line: str) -> str:
    """A heading without its details: "Rice (serves 4, 30 min):" is "Rice"."""
    return re.sub(r"\s*(\([^()]*\))?:?$", "", line.strip("*# "))


def _before_listing(reply: str, titles: Collection[str]) -> str:
    """Cut a recipe or list the model wrote out itself. The exact one follows from code."""
    bare = {_bare_title(t) for t in titles}
    kept = []
    for line in reply.splitlines():
        text = line.strip("*# ")
        if text.startswith(("•", "- ")) or _bare_title(text) in bare:
            break
        kept.append(line)
    return "\n".join(kept).strip()


def _with_shown(reply: str, turn: Turn) -> str:
    """Add what has to be exact: recipes, lists, and the question before a delete."""
    on_screen = [text.splitlines()[0] for text in turn.shown.values() if text]
    if turn.draft_after:
        on_screen.append(turn.draft_after.title)
    parts = [_before_listing(reply, on_screen) if on_screen or turn.shown else reply]
    parts += turn.shown.values()
    if turn.draft_after is not None:
        parts.append(replies.draft(turn.draft_after, turn.lessons))
    else:
        parts += turn.lessons
    if pending := turn.conversation.pending_delete:
        parts.append(f"Delete {pending.title}? Say yes to confirm.")
    return "\n\n".join(p for p in parts if p)


def _outcome(turn: Turn, stopped: bool) -> Outcome:
    actions = turn.actions.worth_telling()
    if stopped:
        return Outcome.ERROR
    if any(a.status in NOT_DONE for a in actions):
        return Outcome.PARTIAL
    if turn.draft_after is not None:
        return Outcome.DRAFTED
    if any(a.status is ActionStatus.WAITING for a in actions):
        return Outcome.NEEDS_INPUT
    changed = any(a.kind is ActionKind.CHANGE for a in actions)
    return Outcome.DONE if changed else Outcome.ANSWERED
