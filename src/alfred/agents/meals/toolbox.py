"""The tools the meals agent can pick from, grouped into skills.

Each tool checks its own preconditions and returns a ToolReport. Logging, the
allowlist and the repeat check live in LoggedToolset, around all of them.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Collection, Sequence
from dataclasses import dataclass
from typing import Any

from pydantic_ai import ModelRetry, RunContext
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.toolsets import FunctionToolset

from alfred.agents.meals import replies
from alfred.agents.meals.approval import approves_draft
from alfred.agents.meals.household import (
    HOME_OCCASION,
    PARTY_OCCASION,
    HouseholdRules,
    find_conflicts,
)
from alfred.agents.meals.interpret import NotInMessageError, RecipeInterpreter
from alfred.agents.meals.outcomes import SkillName
from alfred.agents.meals.page_recipe import PageRecipe
from alfred.agents.meals.recipes import DraftStore, RecipeBook, RecipeNotFoundError, match_title
from alfred.agents.meals.schemas import (
    NeededItem,
    Preference,
    PreferenceKind,
    Recipe,
    RecipeDraft,
    ServingRule,
)
from alfred.agents.meals.servings import scale
from alfred.agents.meals.shopping import ShoppingList
from alfred.agents.meals.turn import Turn
from alfred.prompts import load_prompt
from scaffold.integrations.web_page import PageError
from scaffold.tools.action_log import ActionKind, ActionStatus, ToolReport
from scaffold.tools.logged_toolset import LoggedToolset

Ctx = RunContext[Turn]  # not a `type` alias: Pydantic AI has to recognise it
type Tool = Callable[..., Awaitable[ToolReport]]
type ReadPage = Callable[[str], Awaitable[PageRecipe]]


@dataclass(frozen=True)
class Skill:
    summary: str
    instructions: str


SKILLS: dict[SkillName, Skill] = {
    SkillName.SAVE_RECIPE: Skill(
        "Bring a recipe in from a link or from typed text, correct it, and save it.",
        load_prompt("meals.skill.save_recipe").text,
    ),
    SkillName.SAVED_RECIPES: Skill(
        "Find, read, size, change, favorite or delete saved recipes, and answer questions "
        "about them.",
        load_prompt("meals.skill.saved_recipes").text,
    ),
    SkillName.SHOPPING_LIST: Skill(
        "Add, check off, remove or show things to buy, including a saved recipe's ingredients.",
        load_prompt("meals.skill.shopping_list").text,
    ),
    SkillName.FOOD_RULES: Skill(
        "Remember or look up allergies, dislikes, foods to avoid, and serving sizes.",
        load_prompt("meals.skill.food_rules").text,
    ),
}


_PARTY_RE = re.compile(r"\b(?:part(?:y|ies)|gathering|guests|holiday)\b", re.I)


def _failed(summary: str) -> ToolReport:
    return ToolReport(summary, status=ActionStatus.FAILED)


def _waiting(summary: str) -> ToolReport:
    return ToolReport(summary, status=ActionStatus.WAITING)


def _list(names: Sequence[str]) -> str:
    return " and ".join([", ".join(names[:-1]), names[-1]] if len(names) > 1 else names)


_NO_DRAFT = _failed("There's no recipe waiting to be saved.")


class MealsTools:
    """One method per tool. `catalog` says which skill unlocks it and what it does."""

    def __init__(
        self,
        book: RecipeBook,
        drafts: DraftStore,
        rules: HouseholdRules,
        shopping: ShoppingList,
        interpreter: RecipeInterpreter,
        read_page: ReadPage,
    ) -> None:
        self._book = book
        self._drafts = drafts
        self._rules = rules
        self._shopping = shopping
        self._interpreter = interpreter
        self._read_page = read_page
        look, change = ActionKind.LOOKUP, ActionKind.CHANGE
        self.catalog: dict[str, tuple[SkillName | None, ActionKind, Tool]] = {
            "load_skill": (None, look, self.load_skill),
            "find_recipes": (None, look, self.find_recipes),
            "import_recipe": (SkillName.SAVE_RECIPE, change, self.import_recipe),
            "draft_typed_recipe": (SkillName.SAVE_RECIPE, change, self.draft_typed_recipe),
            "change_draft": (SkillName.SAVE_RECIPE, change, self.change_draft),
            "save_draft": (SkillName.SAVE_RECIPE, change, self.save_draft),
            "discard_draft": (SkillName.SAVE_RECIPE, change, self.discard_draft),
            "read_recipe": (SkillName.SAVED_RECIPES, look, self.read_recipe),
            "change_saved_recipe": (SkillName.SAVED_RECIPES, change, self.change_saved_recipe),
            "set_favorite": (SkillName.SAVED_RECIPES, change, self.set_favorite),
            "delete_recipe": (SkillName.SAVED_RECIPES, change, self.delete_recipe),
            "get_shopping_list": (SkillName.SHOPPING_LIST, look, self.get_shopping_list),
            "add_items": (SkillName.SHOPPING_LIST, change, self.add_items),
            "add_recipe_to_list": (SkillName.SHOPPING_LIST, change, self.add_recipe_to_list),
            "check_items": (SkillName.SHOPPING_LIST, change, self.check_items),
            "remove_items": (SkillName.SHOPPING_LIST, change, self.remove_items),
            "list_food_rules": (SkillName.FOOD_RULES, look, self.list_food_rules),
            "set_preference": (SkillName.FOOD_RULES, change, self.set_preference),
            "remove_preference": (SkillName.FOOD_RULES, change, self.remove_preference),
            "set_serving_rule": (SkillName.FOOD_RULES, change, self.set_serving_rule),
        }

    def tried(self, turn: Turn, skill: SkillName) -> bool:
        """Whether a tool of this skill that changes something was called."""
        return any(
            a.kind is ActionKind.CHANGE and self.catalog[a.tool][0] is skill
            for a in turn.actions.actions
        )

    def toolset(self, allowed: Collection[str]) -> LoggedToolset[Turn]:
        """The tools as the model sees them: only from loaded skills, one at a time."""
        unknown = set(allowed) - set(self.catalog)
        if unknown:
            raise ValueError(f"config/agents.yaml lists unknown meals tools: {sorted(unknown)}")

        def unlocked(ctx: Ctx, tool: ToolDefinition) -> bool:
            return self.catalog[tool.name][0] in {None, *ctx.deps.skills}

        functions = FunctionToolset[Turn](sequential=True, max_retries=2)
        for name, (_, _, function) in self.catalog.items():
            functions.add_function(function, name=name)
        return LoggedToolset(
            functions.filtered(unlocked),
            kinds={name: kind for name, (_, kind, _) in self.catalog.items()},
            allowed=frozenset(allowed),
        )

    async def _recipe(self, recipe_id: str) -> Recipe:
        try:
            return await self._book.get(recipe_id)
        except RecipeNotFoundError:
            # The model often passes the title. Take it if it fits only one recipe.
            matches = match_title(recipe_id, await self._book.find())
            if len(matches) == 1:
                return await self._book.get(matches[0].id)
            raise ModelRetry("No recipe has that id. Get ids from find_recipes.") from None

    async def _serving_rule(self, ctx: Ctx, occasion: str) -> ServingRule:
        # The model tends to leave the occasion at home even when the message says party.
        if occasion == HOME_OCCASION and _PARTY_RE.search(ctx.deps.latest):
            occasion = PARTY_OCCASION
        return await self._rules.serving_rule(occasion)

    async def load_skill(self, ctx: Ctx, name: str) -> ToolReport:
        """Load another skill's instructions and make its tools available."""
        if name not in SKILLS:
            raise ModelRetry(f"The skills are: {', '.join(SKILLS)}.")
        ctx.deps.skills.add(SkillName(name))
        return ToolReport(f"Loaded {name}.", SKILLS[SkillName(name)].instructions)

    # ── save-recipe ──────────────────────────────────────────

    async def _show_draft(self, turn: Turn, draft: RecipeDraft, summary: str) -> ToolReport:
        await self._drafts.put(turn.conversation.id, draft)
        turn.draft_after = draft
        return ToolReport(
            summary,
            {
                "title": draft.title,
                "servings": draft.servings,
                "ingredients": [i.original for i in draft.ingredients],
                "warnings": draft.warnings,
                "note": "The draft is on the user's screen. It is not saved.",
            },
        )

    async def import_recipe(self, ctx: Ctx, url: str) -> ToolReport:
        """Read the recipe on a web page the user linked. Makes a draft and saves nothing."""
        if url not in ctx.deps.conversation.links:
            raise ModelRetry("Use a link exactly as the user sent it.")
        try:
            draft = await self._interpreter.from_page(await self._read_page(url), url)
        except PageError as e:
            return _failed(str(e))
        return await self._show_draft(ctx.deps, draft, f"Read {draft.title} from the link.")

    async def draft_typed_recipe(self, ctx: Ctx, text: str = "") -> ToolReport:  # noqa: ARG002
        """Turn the recipe typed in the user's newest message into a draft. Saves nothing."""
        # `text` is ignored: the model's copy may not match what the user wrote.
        try:
            draft = await self._interpreter.interpret(ctx.deps.latest)
        except NotInMessageError as e:
            return _failed(str(e))
        return await self._show_draft(ctx.deps, draft, f"Wrote up {draft.title}.")

    async def _learn(self, turn: Turn, learned: Sequence[Any]) -> None:
        for lesson in learned:
            await self._rules.set_vague_amount(**lesson.model_dump())
            turn.lessons.append(replies.lesson(lesson))

    async def change_draft(self, ctx: Ctx, change: str = "") -> ToolReport:  # noqa: ARG002
        """Apply every correction in the user's newest message to the draft."""
        turn = ctx.deps
        if turn.draft is None:
            return _NO_DRAFT
        revised, learned = await self._interpreter.revise(turn.draft, turn.latest)
        changes = describe_changes(turn.draft, revised)
        if not changes:
            return _failed("I couldn't tell what to change in the recipe.")
        await self._learn(turn, learned)
        return await self._show_draft(turn, revised, f"Changed the recipe: {'; '.join(changes)}.")

    async def save_draft(self, ctx: Ctx, title: str = "") -> ToolReport:  # noqa: ARG002
        """Save the draft, after the user has seen it and agreed."""
        turn = ctx.deps
        if turn.draft is None:
            return _NO_DRAFT
        if turn.draft_after is not None or not approves_draft(turn.latest):
            return _waiting(f"{turn.draft.title} isn't saved yet. It needs the user's yes first.")
        recipe = await self._book.save(turn.draft)
        await self._drafts.clear(turn.conversation.id)
        turn.draft_before = None
        return ToolReport(f"Saved {recipe.title}.", {"recipe_id": recipe.id})

    async def discard_draft(self, ctx: Ctx) -> ToolReport:
        """Drop the draft because the user doesn't want it."""
        turn = ctx.deps
        if turn.draft is None:
            return _NO_DRAFT
        title = turn.draft.title
        await self._drafts.clear(turn.conversation.id)
        turn.draft_before = turn.draft_after = None
        turn.conversation.waiting = []
        return ToolReport(f"Dropped {title} without saving it.")

    # ── saved-recipes ────────────────────────────────────────

    async def find_recipes(
        self,
        ctx: Ctx,
        query: str = "",
        favorites_only: bool = False,  # noqa: ARG002
    ) -> ToolReport:
        """List saved recipes by words in the title or ingredients. An empty query lists all."""
        found = await self._book.find(query, favorites_only)
        return ToolReport(f"Found {len(found)} saved recipes.", [r.model_dump() for r in found])

    async def read_recipe(
        self,
        ctx: Ctx,
        recipe_id: str,
        people: int | None = None,
        occasion: str = "home",
        show_user: bool = False,
    ) -> ToolReport:
        """Read a saved recipe, sized for a number of people if given."""
        recipe = await self._recipe(recipe_id)
        scaled = scale(recipe, people, await self._serving_rule(ctx, occasion))
        conflicts = find_conflicts(recipe.ingredients, await self._rules.preferences())
        text = replies.scaled_recipe(scaled, conflicts)
        if show_user:
            ctx.deps.shown[recipe.id] = text
        return ToolReport(f"Read {recipe.title}.", text)

    async def change_saved_recipe(self, ctx: Ctx, recipe_id: str) -> ToolReport:
        """Apply the correction in the user's newest message to a saved recipe."""
        recipe = await self._recipe(recipe_id)
        revised, learned = await self._interpreter.revise(recipe, ctx.deps.latest)
        changes = describe_changes(recipe, revised)
        if not changes:
            return _failed(f"I couldn't tell what to change in {recipe.title}.")
        await self._learn(ctx.deps, learned)
        contents = RecipeDraft(**revised.model_dump(exclude={"id", "favorite"}))
        await self._book.update(recipe.id, contents)
        return ToolReport(f"Changed {recipe.title}: {'; '.join(changes)}.")

    async def set_favorite(self, ctx: Ctx, recipe_id: str, favorite: bool = True) -> ToolReport:  # noqa: ARG002
        """Mark or unmark a saved recipe as a favorite."""
        recipe = await self._recipe(recipe_id)
        await self._book.set_favorite(recipe.id, favorite)
        if favorite:
            return ToolReport(f"Marked {recipe.title} as a favorite.")
        return ToolReport(f"{recipe.title} is no longer a favorite.")

    async def delete_recipe(self, ctx: Ctx, recipe_id: str) -> ToolReport:
        """Ask the user to confirm deleting a saved recipe."""
        recipe = await self._recipe(recipe_id)
        ctx.deps.conversation.pending_delete = recipe
        return _waiting(f"{recipe.title} isn't deleted yet. It needs the user's yes first.")

    # ── shopping-list ────────────────────────────────────────

    async def get_shopping_list(self, ctx: Ctx, show_user: bool = False) -> ToolReport:
        """What's left to buy."""
        lines = await self._shopping.lines()
        if show_user:
            ctx.deps.shown["shopping list"] = replies.shopping_list(lines)
        return ToolReport(f"{len(lines)} things on the list.", [line.text for line in lines])

    async def add_items(self, ctx: Ctx, items: list[NeededItem]) -> ToolReport:  # noqa: ARG002
        """Add things the household needs to buy."""
        if not items:
            raise ModelRetry("Give at least one item.")
        await self._shopping.add(items)
        return ToolReport(f"Added {_list([i.item for i in items])} to the shopping list.")

    async def add_recipe_to_list(
        self,
        ctx: Ctx,
        recipe_id: str,
        people: int | None = None,
        occasion: str = "home",  # noqa: ARG002
    ) -> ToolReport:
        """Add a saved recipe's ingredients to the shopping list, sized for the people eating."""
        recipe = await self._recipe(recipe_id)
        scaled = scale(recipe, people, await self._serving_rule(ctx, occasion))
        await self._shopping.add_recipe(scaled)
        size = f" for {scaled.people}" if scaled.people else ""
        return ToolReport(
            f"Added the ingredients for {recipe.title}{size} to the shopping list.", scaled.notes
        )

    async def check_items(self, ctx: Ctx, names: list[str]) -> ToolReport:  # noqa: ARG002
        """Check things off the shopping list because the household has them now."""
        return await self._take_off(names, self._shopping.check, "Checked off {}.")

    async def remove_items(self, ctx: Ctx, names: list[str]) -> ToolReport:  # noqa: ARG002
        """Take things off the shopping list because they aren't wanted."""
        return await self._take_off(names, self._shopping.remove, "Removed {} from the list.")

    async def _take_off(
        self,
        names: list[str],
        take: Callable[[Sequence[str]], Awaitable[list[str]]],
        done_text: str,
    ) -> ToolReport:
        done: list[str] = []
        missing: list[str] = []
        for name in names:
            matched = await take([name])
            done += matched
            missing += [] if matched else [name]
        not_there = f"I didn't see {_list(missing)} on the list." if missing else ""
        if not done:
            return _failed(not_there or "No items were named.")
        return ToolReport(f"{done_text.format(_list(done))} {not_there}".strip())

    # ── food-rules ───────────────────────────────────────────

    async def list_food_rules(self, ctx: Ctx, show_user: bool = False) -> ToolReport:
        """The household's allergies, food preferences and serving sizes."""
        serving = list((await self._rules.serving_rules()).values())
        text = replies.preferences(await self._rules.preferences(), serving)
        if show_user:
            ctx.deps.shown["food rules"] = text
        return ToolReport("Looked up the food rules.", text)

    async def set_preference(
        self,
        ctx: Ctx,
        kind: PreferenceKind,
        subject: str,
        person: str = "",  # noqa: ARG002
    ) -> ToolReport:
        """Remember an allergy or a food someone avoids, dislikes or likes."""
        saved = await self._rules.set_preference(
            Preference(kind=kind, subject=subject, person=person)
        )
        what = f"{replies.PREFERENCE_TITLES[kind].lower()} {saved.subject}"
        return ToolReport(f"Noted for {person or 'the household'}: {what}.")

    async def remove_preference(self, ctx: Ctx, subject: str, person: str = "") -> ToolReport:  # noqa: ARG002
        """Forget a food preference or allergy that no longer applies."""
        if await self._rules.remove_preference(subject, person):
            return ToolReport(f"Forgot the note about {subject}.")
        return _failed(f"I had no note about {subject}{f' for {person}' if person else ''}.")

    async def set_serving_rule(
        self,
        ctx: Ctx,  # noqa: ARG002
        occasion: str = "home",
        protein_lb_per_person: float | None = None,
        is_minimum: bool | None = None,
        usual_people: int | None = None,
    ) -> ToolReport:
        """Change the protein per person or the usual number of people for an occasion."""
        if protein_lb_per_person is None and usual_people is None:
            raise ModelRetry("Give protein_lb_per_person or usual_people.")
        rule = await self._rules.set_serving_rule(
            occasion, protein_lb_per_person, is_minimum, usual_people
        )
        return ToolReport(f"Serving size noted. {replies.rule_line(rule)}.")


def describe_changes(before: RecipeDraft, after: RecipeDraft) -> list[str]:
    """What a correction really did, so the reply can't claim more."""
    changes = []
    old = {i.original: i for i in before.ingredients}
    new = {i.original: i for i in after.ingredients}
    for original, ingredient in old.items():
        if original not in new:
            changes.append(f"took out {ingredient.item}")
        elif new[original] != ingredient:
            amount = replies.format_amount(new[original].quantity, new[original].unit)
            changes.append(f"{new[original].item} is now {amount or 'to taste'}")
    changes += [f"added {i.item}" for original, i in new.items() if original not in old]
    if before.steps != after.steps:
        changes.append("updated the steps")
    if before.title != after.title:
        changes.append(f"renamed it {after.title}")
    if before.servings != after.servings:
        changes.append(f"it serves {after.servings}")
    if before.minutes != after.minutes:
        changes.append(f"it takes {after.minutes} minutes")
    return changes
