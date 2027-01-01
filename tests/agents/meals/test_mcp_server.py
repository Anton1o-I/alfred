"""The MCP tools end to end against a real database, without a model."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

from alfred.agents.meals.household import MealsConfig
from alfred.agents.meals.mcp_server import create_meals_server
from alfred.agents.meals.recipes import DraftStore, match_title
from alfred.agents.meals.schemas import RecipeDraft, RecipeSummary
from scaffold.routing.clients import LiteLLMClient
from scaffold.storage.database import Database

STEW = {
    "title": "Beef Stew",
    "servings": 6,
    "ingredients": [
        {"original": "3 lbs beef", "item": "beef chuck", "quantity": 3, "unit": "lb",
         "is_protein": True, "section": "meat_seafood"},
        {"original": "6 carrots", "item": "carrots", "quantity": 6, "section": "produce"},
        {"original": "4 cups water", "item": "water", "quantity": 4, "unit": "cup"},
        {"original": "salt", "item": "salt", "section": "pantry"},
    ],
    "steps": ["Brown it", "Simmer"],
}  # fmt: skip


@pytest.fixture
async def db():
    database = Database(":memory:")
    await database.initialize()
    yield database
    await database.close()


@pytest.fixture
async def call(db: Database):
    server = create_meals_server(
        db,
        LiteLLMClient(base_url="http://localhost:1", api_key="unused"),
        MealsConfig.load(Path("config")),
    )
    async with Client(server) as client:

        async def _call(tool: str, **arguments: Any) -> Any:
            content = (await client.call_tool(tool, arguments)).structured_content
            return content["result"] if set(content) == {"result"} else content

        _call.client = client
        yield _call


async def test_no_tool_can_send_anything(call: Any) -> None:
    names = {t.name for t in await call.client.list_tools()}
    assert "save_recipe" in names
    assert not [n for n in names if any(w in n for w in ("send", "email", "share", "contact"))]


async def test_recipe_lifecycle(call: Any) -> None:
    saved = await call("save_recipe", draft=STEW)
    assert saved["id"] == "beef-stew"
    assert (await call("save_recipe", draft=STEW))["id"] == "beef-stew-2"
    await call("set_favorite", recipe_id="beef-stew")
    updated = await call("update_recipe", recipe_id="beef-stew", draft={**STEW, "servings": 8})
    assert (updated["servings"], updated["favorite"]) == (8, True)
    favorites = await call("find_recipes", favorites_only=True)
    assert [r["id"] for r in favorites] == ["beef-stew"]
    assert len(await call("find_recipes", query="carrots")) == 2
    assert await call("find_recipes", query="salmon") == []
    await call("delete_recipe", recipe_id="beef-stew")
    with pytest.raises(ToolError, match="No recipe"):
        await call("get_recipe", recipe_id="beef-stew")


async def test_shopping_list_from_recipe(call: Any) -> None:
    await call("save_recipe", draft=STEW)
    await call("add_items", items=[{"item": "carrot", "quantity": 1}, {"item": "paper towels"}])
    for _ in range(2):  # adding the same recipe twice must not double it
        await call("add_recipe_to_list", recipe_id="beef-stew", people=12, occasion="party")
    lines = await call("get_shopping_list")
    assert [x["text"] for x in lines] == ["13 carrot", "6 lb beef chuck", "paper towel", "salt"]
    assert [x["is_staple"] for x in lines] == [False, False, False, True]

    assert await call("check_items", names=["beef"]) == ["beef chuck"]
    assert await call("check_items", names=["caviar"]) == []
    await call("add_recipe_to_list", recipe_id="beef-stew", people=6)
    texts = [x["text"] for x in await call("get_shopping_list")]
    assert "paper towel" in texts


async def test_serving_rules_start_from_config_and_keep_unchanged_parts(call: Any) -> None:
    party = await call("set_serving_rule", occasion="Party", protein_lb_per_person=0.6)
    assert (party["occasion"], party["is_minimum"]) == ("party", True)
    rules = {r["occasion"]: r for r in await call("list_serving_rules")}
    assert rules["home"]["protein_lb_per_person"] == 0.33
    assert rules["party"]["protein_lb_per_person"] == 0.6


async def test_preferences_replace_and_remove(call: Any) -> None:
    await call("set_preference", kind="dislike", subject="Olives", person="Sam")
    await call("set_preference", kind="like", subject="olives", person="Sam")
    assert [p["kind"] for p in await call("list_preferences")] == ["like"]
    assert await call("remove_preference", subject="olives") == 0  # that one is Sam's
    assert await call("remove_preference", subject="olives", person="sam") == 1


async def test_drafts_are_per_conversation(db: Database) -> None:
    drafts = DraftStore(db)
    await drafts.put("a", RecipeDraft(**STEW))
    assert await drafts.get("b") is None
    assert (await drafts.get("a")).title == "Beef Stew"
    await drafts.clear("a")
    assert await drafts.get("a") is None


def test_match_title() -> None:
    def summary(title: str) -> RecipeSummary:
        return RecipeSummary(id=title, title=title, servings=None, minutes=None, favorite=False)

    saved = [summary("Chicken Stew"), summary("Chicken Tacos"), summary("Pancakes")]
    assert [r.title for r in match_title("the stew recipe", saved)] == ["Chicken Stew"]
    assert len(match_title("chicken", saved)) == 2
    assert match_title("lasagna", saved) == []
    assert match_title("", saved) == []


async def test_dozens_are_counted_out(call: Any) -> None:
    await call("add_items", items=[{"item": "eggs", "quantity": 2, "unit": "dozen"}])
    await call("add_items", items=[{"item": "rolls", "quantity": 24, "unit": "dozen"}])
    assert [x["text"] for x in await call("get_shopping_list")] == ["24 egg", "24 roll"]
