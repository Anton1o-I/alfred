"""The shared shopping list. Rows stay separate; merging happens on read."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

from alfred.agents.meals.household import HouseholdRules
from alfred.agents.meals.quantities import format_amount, item_key, merge_items, normalize_unit
from alfred.agents.meals.schemas import ScaledRecipe, Section, ShoppingItem, ShoppingLine

if TYPE_CHECKING:
    from scaffold.storage.database import Database

_NEVER_BOUGHT = frozenset({"water", "ice", "warm water", "cold water", "hot water"})
_DOZEN = "dozen"
_SECTION_ORDER = list(Section)


class ShoppingList:
    def __init__(self, db: Database, rules: HouseholdRules) -> None:
        self._db = db
        self._rules = rules

    async def add(self, items: Sequence[ShoppingItem], recipe_id: str | None = None) -> None:
        if not items:
            return
        values = ", ".join(["(?, ?, ?, ?, ?)"] * len(items))
        params: list[object] = []
        for i in items:
            quantity, unit = i.quantity, normalize_unit(i.unit)
            if unit == _DOZEN:
                # The model sometimes turns "two dozen" into 24 and keeps the word.
                already_counted = quantity is not None and quantity >= 12
                quantity, unit = (quantity if already_counted else (quantity or 1) * 12), ""
            params += [item_key(i.item), quantity, unit, i.section.value, recipe_id]
        await self._db.execute(
            "INSERT INTO shopping_items (item, quantity, unit, section, recipe_id) "
            f"VALUES {values}",
            tuple(params),
        )

    async def add_recipe(self, scaled: ScaledRecipe) -> None:
        """Add a recipe's ingredients. Adding it again replaces its unbought items."""
        recipe = scaled.recipe
        await self._db.execute(
            "DELETE FROM shopping_items WHERE recipe_id = ? AND checked_at IS NULL", (recipe.id,)
        )
        needed = [
            ShoppingItem(**i.model_dump(include={"item", "quantity", "unit", "section"}))
            for i in recipe.ingredients
            if item_key(i.item) not in _NEVER_BOUGHT
        ]
        await self.add(needed, recipe_id=recipe.id)

    async def lines(self) -> list[ShoppingLine]:
        """What's still to buy, merged and in store order, staples last."""
        rows = await self._db.fetch_all(
            "SELECT item, quantity, unit, section FROM shopping_items "
            "WHERE checked_at IS NULL ORDER BY id"
        )
        lines = [
            ShoppingLine(
                **entry.model_dump(),
                text=f"{format_amount(entry.quantity, entry.unit)} {entry.item}".strip(),
                is_staple=self._rules.is_staple(entry.item),
            )
            for entry in merge_items(ShoppingItem(**row) for row in rows)
        ]
        return sorted(lines, key=lambda x: (x.is_staple, _SECTION_ORDER.index(x.section), x.item))

    async def check(self, names: Sequence[str]) -> list[str]:
        """Mark items as bought. Returns the items that matched."""
        return await self._apply(
            names, "UPDATE shopping_items SET checked_at = datetime('now') WHERE id = ?"
        )

    async def remove(self, names: Sequence[str]) -> list[str]:
        return await self._apply(names, "DELETE FROM shopping_items WHERE id = ?")

    async def _apply(self, names: Sequence[str], sql: str) -> list[str]:
        rows = await self._db.fetch_all(
            "SELECT id, item FROM shopping_items WHERE checked_at IS NULL"
        )
        matched: list[str] = []
        for name in names:
            key = item_key(name)
            hits = [r for r in rows if r["item"] == key]
            if not hits:  # "chicken" for "chicken thigh", if only one item fits
                loose = {r["item"] for r in rows if set(key.split()) <= set(r["item"].split())}
                hits = [r for r in rows if r["item"] in loose] if len(loose) == 1 else []
            for row in hits:
                await self._db.execute(sql, (row["id"],))
            matched += sorted({r["item"] for r in hits})
        return matched
