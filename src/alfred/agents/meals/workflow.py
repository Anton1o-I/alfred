"""LangGraph workflow for the meals agent.

understand ─┬─ interpret_recipe ─┐
            ├─ revise_recipe ────┼─ END
            └─ run_command ──────┘

The model decides what was asked for. Code decides which tool runs, so the
model never calls a tool itself.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any, TypedDict

import structlog
from fastmcp import Client, FastMCP
from langgraph.graph import END, StateGraph
from pydantic import Field, TypeAdapter
from pydantic_ai.usage import RunUsage

from alfred.agents.meals import replies
from alfred.agents.meals.household import find_conflicts
from alfred.agents.meals.interpret import RecipeInterpreter
from alfred.agents.meals.outcomes import MealAction, Outcome
from alfred.agents.meals.recipes import DraftStore, match_title
from alfred.agents.meals.schemas import (
    Preference,
    PreferenceKind,
    Recipe,
    RecipeDraft,
    RecipeSummary,
    ScaledRecipe,
    ServingRule,
    ShoppingItem,
    ShoppingLine,
)
from alfred.prompts import load_prompt
from scaffold.routing.typed_models import ModelReply, TypedPrompt

if TYPE_CHECKING:
    from langgraph.graph.state import CompiledStateGraph

    from scaffold.routing.clients import LiteLLMClient

log = structlog.get_logger()

# Enough of a pasted recipe to see that it is one, without filling the
# model's context window.
_UNDERSTAND_CHARS = 1_500
_MAX_TITLES_IN_PROMPT = 80


class CommandItem(ModelReply, ShoppingItem):
    """A shopping item as the model fills it in."""


# The local model reads "we're out of paper towels" as having bought them.
_RAN_OUT_RE = re.compile(r"\b(?:out of|low on|used up|ran out|no more)\b", re.I)
_LIST_REMOVALS = frozenset({MealAction.CHECK_ITEMS, MealAction.REMOVE_ITEMS})


class MealCommand(ModelReply):
    action: MealAction
    recipe: str | None = None
    query: str | None = None
    favorites_only: bool = False
    people: int | None = Field(default=None, ge=1, le=500)
    occasion: str | None = None
    items: list[CommandItem] = []
    kind: PreferenceKind | None = None
    subject: str | None = None
    person: str | None = None
    protein_lb_per_person: float | None = Field(default=None, gt=0, le=5)
    is_minimum: bool | None = None


class MealsState(TypedDict, total=False):
    message: str  # may include earlier turns
    latest: str  # the newest message only
    conversation_id: str
    command: MealCommand
    reply: str
    outcome: str
    usage: RunUsage


class MealsTools:
    """Typed access to the MCP tools through FastMCP's in-process client."""

    def __init__(self, server: FastMCP) -> None:
        self._server = server

    async def call[T](self, returns: type[T], tool: str, **arguments: Any) -> T:
        async with Client(self._server) as client:
            result = await client.call_tool(tool, arguments)
        content = result.structured_content or {}
        # MCP results are objects, so FastMCP wraps lists and scalars.
        value = content["result"] if set(content) == {"result"} else content
        return TypeAdapter(returns).validate_python(value)


class RecipeUnclearError(Exception):
    """The message doesn't point at exactly one saved recipe."""


type Reply = tuple[str, Outcome]
type Handler = Callable[[MealCommand, str], Awaitable[Reply]]


class CommandHandlers:
    """One method per action that needs no further model call."""

    def __init__(self, tools: MealsTools, drafts: DraftStore) -> None:
        self._tools = tools
        self._drafts = drafts
        self._by_action: dict[MealAction, Handler] = {
            MealAction.APPROVE_DRAFT: self._approve_draft,
            MealAction.DISCARD_DRAFT: self._discard_draft,
            MealAction.SHOW_RECIPE: self._show_recipe,
            MealAction.FIND_RECIPES: self._find_recipes,
            MealAction.FAVORITE: self._favorite,
            MealAction.UNFAVORITE: self._favorite,
            MealAction.DELETE_RECIPE: self._delete_recipe,
            MealAction.SET_PREFERENCE: self._set_preference,
            MealAction.REMOVE_PREFERENCE: self._remove_preference,
            MealAction.SHOW_PREFERENCES: self._show_preferences,
            MealAction.SET_SERVING_RULE: self._set_serving_rule,
            MealAction.ADD_RECIPE_TO_LIST: self._add_recipe_to_list,
            MealAction.ADD_ITEMS: self._add_items,
            MealAction.CHECK_ITEMS: self._check_items,
            MealAction.REMOVE_ITEMS: self._remove_items,
            MealAction.SHOW_LIST: self._show_list,
        }

    async def run(self, command: MealCommand, conversation_id: str) -> Reply:
        if command.action is MealAction.NOT_AVAILABLE:
            return replies.NOT_AVAILABLE, Outcome.NOT_AVAILABLE
        handler = self._by_action.get(command.action)
        if handler is None:
            return replies.UNCLEAR, Outcome.NEEDS_INPUT
        try:
            return await handler(command, conversation_id)
        except RecipeUnclearError as question:
            return str(question), Outcome.NEEDS_INPUT

    async def find_one(self, wanted: str | None) -> RecipeSummary:
        """The saved recipe a name refers to, or RecipeUnclearError with a question."""
        saved = await self._tools.call(list[RecipeSummary], "find_recipes")
        matches = match_title(wanted or "", saved)
        if len(matches) != 1:
            raise RecipeUnclearError(replies.which_recipe(wanted, matches))
        return matches[0]

    async def _approve_draft(self, _: MealCommand, conversation_id: str) -> Reply:
        draft = await self._drafts.get(conversation_id)
        if draft is None:
            return replies.NO_DRAFT, Outcome.NEEDS_INPUT
        recipe = await self._tools.call(Recipe, "save_recipe", draft=draft.model_dump(mode="json"))
        await self._drafts.clear(conversation_id)
        return replies.saved(recipe), Outcome.DONE

    async def _discard_draft(self, _: MealCommand, conversation_id: str) -> Reply:
        await self._drafts.clear(conversation_id)
        return replies.DISCARDED, Outcome.DONE

    async def _show_recipe(self, command: MealCommand, _: str) -> Reply:
        found = await self.find_one(command.recipe)
        scaled = await self._tools.call(
            ScaledRecipe,
            "scale_recipe",
            recipe_id=found.id,
            people=command.people,
            occasion=command.occasion or "home",
        )
        preferences = await self._tools.call(list[Preference], "list_preferences")
        conflicts = find_conflicts(scaled.recipe.ingredients, preferences)
        return replies.scaled_recipe(scaled, conflicts), Outcome.DONE

    async def _find_recipes(self, command: MealCommand, _: str) -> Reply:
        found = await self._tools.call(
            list[RecipeSummary],
            "find_recipes",
            query=command.query or "",
            favorites_only=command.favorites_only,
        )
        return replies.recipe_list(found, command.query), Outcome.DONE

    async def _favorite(self, command: MealCommand, _: str) -> Reply:
        found = await self.find_one(command.recipe)
        is_favorite = command.action is MealAction.FAVORITE
        await self._tools.call(Recipe, "set_favorite", recipe_id=found.id, favorite=is_favorite)
        return replies.favorite(found.title, is_favorite), Outcome.DONE

    async def _delete_recipe(self, command: MealCommand, _: str) -> Reply:
        found = await self.find_one(command.recipe)
        await self._tools.call(Recipe, "delete_recipe", recipe_id=found.id)
        return replies.deleted(found.title), Outcome.DONE

    async def _set_preference(self, command: MealCommand, _: str) -> Reply:
        if not command.subject or command.kind is None:
            return replies.UNCLEAR, Outcome.NEEDS_INPUT
        preference = await self._tools.call(
            Preference,
            "set_preference",
            kind=command.kind.value,
            subject=command.subject,
            person=command.person or "",
        )
        return replies.preference_saved(preference), Outcome.DONE

    async def _remove_preference(self, command: MealCommand, _: str) -> Reply:
        if not command.subject:
            return replies.UNCLEAR, Outcome.NEEDS_INPUT
        count = await self._tools.call(
            int, "remove_preference", subject=command.subject, person=command.person or ""
        )
        return replies.preference_removed(command.subject, count), Outcome.DONE

    async def _show_preferences(self, _: MealCommand, __: str) -> Reply:
        preferences = await self._tools.call(list[Preference], "list_preferences")
        rules = await self._tools.call(list[ServingRule], "list_serving_rules")
        return replies.preferences(preferences, rules), Outcome.DONE

    async def _set_serving_rule(self, command: MealCommand, _: str) -> Reply:
        if command.protein_lb_per_person is None and command.people is None:
            return replies.UNCLEAR, Outcome.NEEDS_INPUT
        rule = await self._tools.call(
            ServingRule,
            "set_serving_rule",
            occasion=command.occasion or "home",
            protein_lb_per_person=command.protein_lb_per_person,
            is_minimum=command.is_minimum,
            default_people=command.people,
        )
        return replies.serving_rule_saved(rule), Outcome.DONE

    async def _add_recipe_to_list(self, command: MealCommand, _: str) -> Reply:
        found = await self.find_one(command.recipe)
        scaled = await self._tools.call(
            ScaledRecipe,
            "add_recipe_to_list",
            recipe_id=found.id,
            people=command.people,
            occasion=command.occasion or "home",
        )
        return replies.added_recipe(scaled), Outcome.DONE

    async def _add_items(self, command: MealCommand, _: str) -> Reply:
        if not command.items:
            return replies.UNCLEAR, Outcome.NEEDS_INPUT
        items = [i.model_dump(mode="json") for i in command.items]
        await self._tools.call(list[ShoppingLine], "add_items", items=items)
        return replies.changed_items("Added", [i.item for i in command.items]), Outcome.DONE

    async def _check_items(self, command: MealCommand, _: str) -> Reply:
        return await self._take_off_list(command, "check_items", "Checked off")

    async def _remove_items(self, command: MealCommand, _: str) -> Reply:
        return await self._take_off_list(command, "remove_items", "Removed")

    async def _take_off_list(self, command: MealCommand, tool: str, verb: str) -> Reply:
        done, missing = [], []
        for item in command.items:
            matched = await self._tools.call(list[str], tool, names=[item.item])
            done += matched
            missing += [] if matched else [item.item]
        if not done and not missing:
            return replies.UNCLEAR, Outcome.NEEDS_INPUT
        return replies.changed_items(verb, done, missing), Outcome.DONE

    async def _show_list(self, _: MealCommand, __: str) -> Reply:
        lines = await self._tools.call(list[ShoppingLine], "get_shopping_list")
        return replies.shopping_list(lines), Outcome.DONE


def _understand_prompt(state: MealsState, titles: list[str], draft: RecipeDraft | None) -> str:
    latest = state["latest"]
    message = state["message"].replace(latest, latest[:_UNDERSTAND_CHARS])
    waiting = f'"{draft.title}"' if draft else "none"
    saved = "; ".join(titles[:_MAX_TITLES_IN_PROMPT]) or "none"
    return f"Recipe waiting for approval: {waiting}\nSaved recipe titles: {saved}\n\n{message}"


def build_meals_graph(
    client: LiteLLMClient, server: FastMCP, drafts: DraftStore, interpreter: RecipeInterpreter
) -> CompiledStateGraph:
    tools = MealsTools(server)
    handlers = CommandHandlers(tools, drafts)
    understand_prompt = TypedPrompt(client, load_prompt("meals.understand").body, MealCommand)

    async def understand(state: MealsState) -> dict[str, Any]:
        saved = await tools.call(list[RecipeSummary], "find_recipes")
        draft = await drafts.get(state["conversation_id"])
        command = await understand_prompt.run(
            _understand_prompt(state, [r.title for r in saved], draft), usage=state["usage"]
        )
        if command.action in _LIST_REMOVALS and _RAN_OUT_RE.search(state["latest"]):
            command = command.model_copy(update={"action": MealAction.ADD_ITEMS})
        log.info("meals_understood", action=command.action.value)
        return {"command": command}

    async def interpret_recipe(state: MealsState) -> dict[str, Any]:
        draft = await tools.call(RecipeDraft, "interpret_recipe", text=state["latest"])
        if not draft.ingredients:
            return {"reply": replies.UNCLEAR, "outcome": Outcome.NEEDS_INPUT}
        await drafts.put(state["conversation_id"], draft)
        return {"reply": replies.draft(draft), "outcome": Outcome.DRAFTED}

    async def revise_recipe(state: MealsState) -> dict[str, Any]:
        """Change the waiting draft, or a saved recipe if one is named."""
        command, conversation_id = state["command"], state["conversation_id"]
        waiting = await drafts.get(conversation_id)
        recipe_id = None
        target = waiting
        if waiting is None or (command.recipe and not _same_title(command.recipe, waiting)):
            try:
                recipe_id = (await handlers.find_one(command.recipe)).id
            except RecipeUnclearError as question:
                return {"reply": str(question), "outcome": Outcome.NEEDS_INPUT}
            target = await tools.call(Recipe, "get_recipe", recipe_id=recipe_id)
        assert target is not None
        revised, learned = await interpreter.revise(target, state["latest"])
        if revised.model_copy(update={"warnings": target.warnings}) == target:
            return {"reply": replies.NO_CHANGE, "outcome": Outcome.NEEDS_INPUT}
        for lesson in learned:
            await tools.call(str, "set_vague_amount", **lesson.model_dump())
        if recipe_id is None:
            await drafts.put(conversation_id, revised)
            return {"reply": replies.draft(revised, learned), "outcome": Outcome.DRAFTED}
        contents = RecipeDraft(**revised.model_dump(exclude={"id", "favorite"}))
        await tools.call(
            Recipe, "update_recipe", recipe_id=recipe_id, draft=contents.model_dump(mode="json")
        )
        return {"reply": replies.updated(revised, learned), "outcome": Outcome.DONE}

    async def run_command(state: MealsState) -> dict[str, Any]:
        reply, outcome = await handlers.run(state["command"], state["conversation_id"])
        return {"reply": reply, "outcome": outcome}

    def route(state: MealsState) -> str:
        special = {
            MealAction.NEW_RECIPE: "interpret_recipe",
            MealAction.REVISE: "revise_recipe",
        }
        return special.get(state["command"].action, "run_command")

    graph = StateGraph(MealsState)
    graph.add_node("understand", understand)
    graph.set_entry_point("understand")
    branches = {
        "interpret_recipe": interpret_recipe,
        "revise_recipe": revise_recipe,
        "run_command": run_command,
    }
    for name, node in branches.items():
        graph.add_node(name, node)
        graph.add_edge(name, END)
    graph.add_conditional_edges("understand", route, {name: name for name in branches})
    return graph.compile()


def _same_title(wanted: str, draft: RecipeDraft) -> bool:
    summary = RecipeSummary(id="", title=draft.title, servings=None, minutes=None, favorite=False)
    return bool(match_title(wanted, [summary]))
