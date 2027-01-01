"""The meals tools, as an MCP server.

One definition of each tool, used two ways: Alfred calls them in-process, and
other apps connect through `alfred meals-mcp`. Emailing a recipe is left out on
purpose, because a connected app could then email people without the
confirmation Alfred asks for.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from fastmcp import FastMCP

from alfred.agents.meals.household import HouseholdRules, MealsConfig
from alfred.agents.meals.interpret import RecipeInterpreter
from alfred.agents.meals.page_recipe import read_recipe_page
from alfred.agents.meals.recipes import RecipeBook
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
from alfred.agents.meals.servings import scale
from alfred.agents.meals.shopping import ShoppingList

if TYPE_CHECKING:
    from scaffold.routing.clients import LiteLLMClient
    from scaffold.storage.database import Database

_READ_ONLY: dict[str, Any] = {"readOnlyHint": True}
_DELETES: dict[str, Any] = {"destructiveHint": True}


def create_meals_server(db: Database, client: LiteLLMClient, config: MealsConfig) -> FastMCP:
    rules = HouseholdRules(db, config)
    book = RecipeBook(db)
    shopping = ShoppingList(db, rules)
    interpreter = RecipeInterpreter(client, rules)
    server: FastMCP = FastMCP(
        "meals",
        instructions=(
            "A household's recipes, food preferences, serving sizes and shopping list. "
            "Recipe ids come from find_recipes. Show a draft to the user before saving it."
        ),
    )
    _add_recipe_tools(server, book, interpreter, rules)
    _add_household_tools(server, rules)
    _add_shopping_tools(server, shopping, book, rules)
    return server


def _add_recipe_tools(
    server: FastMCP, book: RecipeBook, interpreter: RecipeInterpreter, rules: HouseholdRules
) -> None:
    @server.tool(annotations=_READ_ONLY)
    async def interpret_recipe(text: str) -> RecipeDraft:
        """Turn a recipe written any way, including vague amounts, into a structured
        draft. Nothing is saved. Check `warnings` and `estimated` amounts."""
        return await interpreter.interpret(text)

    @server.tool(annotations=_READ_ONLY)
    async def import_recipe(url: str) -> RecipeDraft:
        """Read the recipe a public web page publishes into a draft. Nothing is saved."""
        return await interpreter.from_page(await read_recipe_page(url), url)

    @server.tool
    async def save_recipe(draft: RecipeDraft) -> Recipe:
        """Save a recipe the user has approved."""
        return await book.save(draft)

    @server.tool
    async def update_recipe(recipe_id: str, draft: RecipeDraft) -> Recipe:
        """Replace a saved recipe's contents. Its favorite mark is kept."""
        return await book.update(recipe_id, draft)

    @server.tool(annotations=_READ_ONLY)
    async def find_recipes(query: str = "", favorites_only: bool = False) -> list[RecipeSummary]:
        """List saved recipes whose title or ingredients match every word. An empty
        query lists them all."""
        return await book.find(query, favorites_only)

    @server.tool(annotations=_READ_ONLY)
    async def get_recipe(recipe_id: str) -> Recipe:
        """Get one saved recipe as written."""
        return await book.get(recipe_id)

    @server.tool(annotations=_READ_ONLY)
    async def scale_recipe(
        recipe_id: str, people: int | None = None, occasion: str = "home"
    ) -> ScaledRecipe:
        """Get a recipe sized for a number of people, using the household's protein
        per person for the occasion ("home", "party", or one they added)."""
        return scale(await book.get(recipe_id), people, await rules.serving_rule(occasion))

    @server.tool
    async def set_favorite(recipe_id: str, favorite: bool = True) -> Recipe:
        """Mark or unmark a recipe as a favorite."""
        return await book.set_favorite(recipe_id, favorite)

    @server.tool(annotations=_DELETES)
    async def delete_recipe(recipe_id: str) -> Recipe:
        """Remove a recipe from the saved recipes."""
        return await book.delete(recipe_id)


def _add_household_tools(server: FastMCP, rules: HouseholdRules) -> None:
    @server.tool
    async def set_preference(kind: PreferenceKind, subject: str, person: str = "") -> Preference:
        """Remember an allergy or a food someone avoids, dislikes or likes. Leave
        person empty for the whole household."""
        return await rules.set_preference(Preference(kind=kind, subject=subject, person=person))

    @server.tool(annotations=_DELETES)
    async def remove_preference(subject: str, person: str = "") -> int:
        """Forget a food preference. Returns how many were removed."""
        return await rules.remove_preference(subject, person)

    @server.tool(annotations=_READ_ONLY)
    async def list_preferences() -> list[Preference]:
        """List the household's food preferences and allergies."""
        return await rules.preferences()

    @server.tool(annotations=_READ_ONLY)
    async def list_serving_rules() -> list[ServingRule]:
        """List protein per person for each occasion."""
        return list((await rules.serving_rules()).values())

    @server.tool
    async def set_serving_rule(
        occasion: str,
        protein_lb_per_person: float | None = None,
        is_minimum: bool | None = None,
        default_people: int | None = None,
    ) -> ServingRule:
        """Change the serving size for an occasion. Parts left out stay the same."""
        return await rules.set_serving_rule(
            occasion, protein_lb_per_person, is_minimum, default_people
        )

    @server.tool
    async def set_vague_amount(word: str, quantity: float, unit: str) -> str:
        """Remember what this household means by a word like "glug" or "handful"."""
        await rules.set_vague_amount(word, quantity, unit)
        return word


def _add_shopping_tools(
    server: FastMCP, shopping: ShoppingList, book: RecipeBook, rules: HouseholdRules
) -> None:
    @server.tool(annotations=_READ_ONLY)
    async def get_shopping_list() -> list[ShoppingLine]:
        """What's left to buy, merged and in store order."""
        return await shopping.lines()

    @server.tool
    async def add_items(items: list[ShoppingItem]) -> list[ShoppingLine]:
        """Add things to the shopping list. Returns the whole list."""
        await shopping.add(items)
        return await shopping.lines()

    @server.tool
    async def add_recipe_to_list(
        recipe_id: str, people: int | None = None, occasion: str = "home"
    ) -> ScaledRecipe:
        """Add a recipe's ingredients, sized for the people eating. Adding the same
        recipe again replaces its earlier amounts."""
        scaled = scale(await book.get(recipe_id), people, await rules.serving_rule(occasion))
        await shopping.add_recipe(scaled)
        return scaled

    @server.tool
    async def check_items(names: list[str]) -> list[str]:
        """Mark items as bought. Returns the names that matched."""
        return await shopping.check(names)

    @server.tool(annotations=_DELETES)
    async def remove_items(names: list[str]) -> list[str]:
        """Take items off the list. Returns the names that matched."""
        return await shopping.remove(names)


async def run_stdio(config_dir: Path) -> None:
    """Serve the tools over stdio for Claude Code, Claude Desktop and others."""
    import os

    from scaffold.core.config import init_settings
    from scaffold.routing.clients import LiteLLMClient
    from scaffold.storage.database import Database

    settings = init_settings(config_dir)
    # The connecting app chooses the working directory, so a relative path has to
    # be read from the project instead.
    db = Database(str(config_dir.parent / settings.database_path))
    await db.initialize()
    client = LiteLLMClient(
        base_url=settings.litellm.base_url,
        api_key=os.environ.get(settings.litellm.api_key_env, ""),
    )
    try:
        server = create_meals_server(db, client, MealsConfig.load(config_dir))
        await server.run_async(transport="stdio", show_banner=False)
    finally:
        await client.close()
        await db.close()
