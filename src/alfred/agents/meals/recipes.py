"""The saved recipes, and drafts waiting for approval."""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Any

from alfred.agents.meals.quantities import item_key
from alfred.agents.meals.schemas import Recipe, RecipeDraft, RecipeSummary

if TYPE_CHECKING:
    from scaffold.storage.database import Database

_DRAFT_LIFETIME = "-1 day"
# Words that ask for recipes without describing one.
_QUERY_FILLER = frozenset(
    {"all", "any", "every", "everything", "my", "our", "the", "recipe", "favorite", "saved"}
)


class RecipeNotFoundError(LookupError):
    """No saved recipe has this id."""


def _slug(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", title.lower().replace("'", "")).strip("-") or "recipe"


def _to_recipe(row: dict[str, Any]) -> Recipe:
    return Recipe(
        **{
            **row,
            "ingredients": json.loads(row["ingredients"]),
            "steps": json.loads(row["steps"]),
        }
    )


def match_title(wanted: str, recipes: list[RecipeSummary]) -> list[RecipeSummary]:
    """Recipes a loose name could mean, best match only. More than one is a tie."""
    words = set(item_key(w) for w in wanted.split()) - {"the", "recipe", "a", "my", "our"}
    if not words:
        return []
    exact = [r for r in recipes if r.title.lower() == wanted.strip().lower()]
    if exact:
        return exact
    scored = [(len(words & {item_key(w) for w in r.title.split()}), r) for r in recipes]
    best = max((score for score, _ in scored), default=0)
    if best * 2 < len(words) or best == 0:
        return []
    return [r for score, r in scored if score == best]


class RecipeBook:
    def __init__(self, db: Database) -> None:
        self._db = db

    async def save(self, draft: RecipeDraft) -> Recipe:
        taken = {r["id"] for r in await self._db.fetch_all("SELECT id FROM recipes")}
        base = recipe_id = _slug(draft.title)
        suffix = 2
        while recipe_id in taken:
            recipe_id = f"{base}-{suffix}"
            suffix += 1
        await self._db.execute(
            "INSERT INTO recipes (title, servings, minutes, ingredients, steps, source_text, id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (*self._columns(draft), recipe_id),
        )
        return await self.get(recipe_id)

    async def update(self, recipe_id: str, draft: RecipeDraft) -> Recipe:
        await self.get(recipe_id)
        await self._db.execute(
            "UPDATE recipes SET title = ?, servings = ?, minutes = ?, ingredients = ?, "
            "steps = ?, source_text = ? WHERE id = ?",
            (*self._columns(draft), recipe_id),
        )
        return await self.get(recipe_id)

    @staticmethod
    def _columns(draft: RecipeDraft) -> tuple[Any, ...]:
        return (
            draft.title.strip(),
            draft.servings,
            draft.minutes,
            json.dumps([i.model_dump(mode="json") for i in draft.ingredients]),
            json.dumps(draft.steps),
            draft.source_text,
        )

    async def get(self, recipe_id: str) -> Recipe:
        row = await self._db.fetch_one(
            "SELECT * FROM recipes WHERE id = ? AND active = 1", (recipe_id,)
        )
        if row is None:
            raise RecipeNotFoundError(f"No recipe with id '{recipe_id}'")
        return _to_recipe(row)

    async def find(self, query: str = "", favorites_only: bool = False) -> list[RecipeSummary]:
        """Recipes whose title or ingredients contain every word of the query."""
        rows = await self._db.fetch_all(
            "SELECT * FROM recipes WHERE active = 1 ORDER BY favorite DESC, title"
        )
        words = [w for w in map(item_key, query.split()) if w not in _QUERY_FILLER]
        found = []
        for recipe in map(_to_recipe, rows):
            text = f"{recipe.title} {' '.join(i.item for i in recipe.ingredients)}".lower()
            if all(w in text for w in words) and (recipe.favorite or not favorites_only):
                found.append(RecipeSummary(**recipe.model_dump()))
        return found

    async def set_favorite(self, recipe_id: str, favorite: bool) -> Recipe:
        await self.get(recipe_id)
        await self._db.execute(
            "UPDATE recipes SET favorite = ? WHERE id = ?", (favorite, recipe_id)
        )
        return await self.get(recipe_id)

    async def delete(self, recipe_id: str) -> Recipe:
        """Hide the recipe. The row stays, so a mistake can be undone."""
        recipe = await self.get(recipe_id)
        await self._db.execute("UPDATE recipes SET active = 0 WHERE id = ?", (recipe_id,))
        return recipe


class DraftStore:
    """The one recipe each conversation is waiting to approve."""

    def __init__(self, db: Database) -> None:
        self._db = db

    async def get(self, conversation_id: str) -> RecipeDraft | None:
        row = await self._db.fetch_one(
            "SELECT draft FROM recipe_drafts "
            "WHERE conversation_id = ? AND updated_at > datetime('now', ?)",
            (conversation_id, _DRAFT_LIFETIME),
        )
        return RecipeDraft.model_validate_json(row["draft"]) if row else None

    async def put(self, conversation_id: str, draft: RecipeDraft) -> None:
        await self._db.execute(
            "DELETE FROM recipe_drafts WHERE updated_at <= datetime('now', ?)", (_DRAFT_LIFETIME,)
        )
        await self._db.execute(
            "INSERT OR REPLACE INTO recipe_drafts (conversation_id, draft) VALUES (?, ?)",
            (conversation_id, draft.model_dump_json()),
        )

    async def clear(self, conversation_id: str) -> None:
        await self._db.execute(
            "DELETE FROM recipe_drafts WHERE conversation_id = ?", (conversation_id,)
        )
