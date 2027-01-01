"""What the household has told Alfred: food preferences, serving rules, vague amounts."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import yaml
from pydantic import BaseModel

from alfred.agents.meals.quantities import item_key, normalize_unit
from alfred.agents.meals.schemas import Ingredient, Preference, PreferenceKind, ServingRule

if TYPE_CHECKING:
    from scaffold.storage.database import Database

HOME_OCCASION = "home"
PARTY_OCCASION = "party"

# Foods that belong to a commonly avoided group. Name matching can't see
# inside a product, so this helps but does not replace reading labels.
_FOOD_GROUPS: dict[str, frozenset[str]] = {
    "nut": frozenset({"almond", "walnut", "pecan", "cashew", "pistachio", "hazelnut", "macadamia",
                      "peanut", "pesto", "nutella", "marzipan", "praline"}),
    "dairy": frozenset({"milk", "butter", "cheese", "cream", "yogurt", "parmesan", "mozzarella",
                        "cheddar", "feta", "ricotta", "ghee", "buttermilk", "pesto"}),
    "shellfish": frozenset({"shrimp", "prawn", "crab", "lobster", "clam", "mussel", "oyster",
                            "scallop"}),
    "fish": frozenset({"salmon", "tuna", "cod", "tilapia", "halibut", "trout", "anchovy",
                       "sardine", "worcestershire"}),
    "gluten": frozenset({"flour", "bread", "pasta", "spaghetti", "noodle", "couscous", "barley",
                         "breadcrumb", "panko", "beer", "soy sauce"}),
    "egg": frozenset({"mayonnaise", "mayo", "aioli", "meringue"}),
    "soy": frozenset({"tofu", "tempeh", "edamame", "miso", "tamari"}),
    "sesame": frozenset({"tahini", "hummus", "halva"}),
    "pork": frozenset({"bacon", "ham", "prosciutto", "pancetta", "chorizo", "lard"}),
}  # fmt: skip
_GROUP_ALIASES = {"tree nut": "nut", "wheat": "gluten", "seafood": "shellfish", "lactose": "dairy"}


class MealsConfig(BaseModel):
    serving_rules: list[ServingRule]
    pantry_staples: list[str] = []

    @classmethod
    def load(cls, config_dir: Path) -> MealsConfig:
        return cls(**yaml.safe_load((config_dir / "meals.yaml").read_text()))


def find_conflicts(ingredients: list[Ingredient], preferences: list[Preference]) -> list[str]:
    """Describe each ingredient that clashes with an allergy or an "avoid"."""
    found = []
    for pref in preferences:
        if pref.kind not in (PreferenceKind.ALLERGY, PreferenceKind.AVOID):
            continue
        subject = item_key(pref.subject)
        group = _FOOD_GROUPS.get(_GROUP_ALIASES.get(subject, subject), frozenset())
        terms = {subject, *group}
        for ingredient in ingredients:
            words = f"{ingredient.item} {ingredient.original}".lower()
            padded = " " + " ".join(item_key(w) for w in words.split()) + " "
            if any(f" {term} " in padded for term in terms):
                who = pref.person or "your household"
                verb = "is allergic to" if pref.kind is PreferenceKind.ALLERGY else "avoids"
                found.append(f"Contains {ingredient.item}, and {who} {verb} {pref.subject}.")
    return found


class HouseholdRules:
    def __init__(self, db: Database, config: MealsConfig) -> None:
        self._db = db
        self._config = config
        self._staples = frozenset(item_key(s) for s in config.pantry_staples)

    def is_staple(self, item: str) -> bool:
        return item_key(item) in self._staples

    async def set_preference(self, preference: Preference) -> Preference:
        saved = preference.model_copy(update={"subject": preference.subject.strip().lower()})
        await self._db.execute(
            "INSERT OR REPLACE INTO food_preferences (subject, person, kind) VALUES (?, ?, ?)",
            (saved.subject, saved.person, saved.kind.value),
        )
        return saved

    async def remove_preference(self, subject: str, person: str = "") -> int:
        """Remove by subject. With no person given, only the household-wide one goes."""
        wanted = item_key(subject)
        removed = 0
        for pref in await self.preferences():
            if item_key(pref.subject) == wanted and pref.person.lower() == person.lower():
                cursor = await self._db.execute(
                    "DELETE FROM food_preferences WHERE subject = ? AND person = ?",
                    (pref.subject, pref.person),
                )
                removed += cursor.rowcount
        return removed

    async def preferences(self) -> list[Preference]:
        rows = await self._db.fetch_all("SELECT * FROM food_preferences ORDER BY kind, subject")
        return [Preference(**row) for row in rows]

    async def serving_rules(self) -> dict[str, ServingRule]:
        rules = {r.occasion: r for r in self._config.serving_rules}
        for row in await self._db.fetch_all("SELECT * FROM serving_rules"):
            rules[row["occasion"]] = ServingRule(**row)
        return rules

    async def serving_rule(self, occasion: str | None) -> ServingRule:
        """The rule for an occasion. Unknown occasions use the home rule."""
        rules = await self.serving_rules()
        return rules.get((occasion or HOME_OCCASION).strip().lower()) or rules[HOME_OCCASION]

    async def set_serving_rule(
        self,
        occasion: str,
        protein_lb_per_person: float | None = None,
        is_minimum: bool | None = None,
        default_people: int | None = None,
    ) -> ServingRule:
        """Change the parts given and keep the rest."""
        current = await self.serving_rule(occasion)
        changes = {
            "protein_lb_per_person": protein_lb_per_person,
            "is_minimum": is_minimum,
            "default_people": default_people,
        }
        rule = ServingRule(
            **{
                **current.model_dump(),
                **{k: v for k, v in changes.items() if v is not None},
                "occasion": occasion.strip().lower(),
            }
        )
        await self._db.execute(
            "INSERT OR REPLACE INTO serving_rules "
            "(occasion, protein_lb_per_person, is_minimum, default_people) VALUES (?, ?, ?, ?)",
            (rule.occasion, rule.protein_lb_per_person, rule.is_minimum, rule.default_people),
        )
        return rule

    async def vague_amounts(self) -> dict[str, tuple[float, str]]:
        rows = await self._db.fetch_all("SELECT * FROM vague_amounts")
        return {r["word"]: (r["quantity"], r["unit"]) for r in rows}

    async def set_vague_amount(self, word: str, quantity: float, unit: str) -> None:
        await self._db.execute(
            "INSERT OR REPLACE INTO vague_amounts (word, quantity, unit) VALUES (?, ?, ?)",
            (item_key(word), quantity, normalize_unit(unit)),
        )
