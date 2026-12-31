"""Works out how much of a recipe to make for a number of people. Pure code."""

from __future__ import annotations

import re

from alfred.agents.meals.quantities import pounds, simplify
from alfred.agents.meals.schemas import Recipe, ScaledRecipe, ServingRule

# Below this much per serving the protein is a flavoring (bacon in a pasta),
# so sizing the dish by it would be wrong.
_MAIN_PROTEIN_LB_PER_SERVING = 0.1
_BONE_IN = re.compile(
    r"\b(bone-in|wings?|ribs?|drumsticks?|whole chicken|whole turkey|shanks?)\b", re.I
)


def protein_pounds(recipe: Recipe) -> float:
    weights = (pounds(i.quantity, i.unit) for i in recipe.ingredients if i.is_protein)
    return sum(w for w in weights if w is not None)


def scale_factor(recipe: Recipe, people: int, rule: ServingRule) -> tuple[float, list[str]]:
    """Return (multiplier, notes explaining it)."""
    by_headcount = people / recipe.servings if recipe.servings else None
    protein = protein_pounds(recipe)
    is_accent = (
        recipe.servings is not None and protein / recipe.servings < _MAIN_PROTEIN_LB_PER_SERVING
    )
    if protein == 0 or is_accent:
        if by_headcount is None:
            return 1.0, ["The recipe doesn't say how many it serves, so I left it as written."]
        return by_headcount, ["Scaled by number of people, since there's no main protein weight."]

    needed = people * rule.protein_lb_per_person
    factor = needed / protein
    if rule.is_minimum and by_headcount is not None:
        factor = max(factor, by_headcount)
    notes = [
        f"{protein * factor:.1f} lb of protein for {people}, "
        f"{protein * factor / people:.2f} lb each."
    ]
    if any(i.is_protein and _BONE_IN.search(f"{i.original} {i.item}") for i in recipe.ingredients):
        notes.append("This cut has bones, so there's less meat than the weight suggests.")
    return factor, notes


def scale(recipe: Recipe, people: int | None, rule: ServingRule) -> ScaledRecipe:
    """Scale every ingredient together so the seasoning stays balanced."""
    people = people or rule.default_people
    if people is None:
        return ScaledRecipe(
            recipe=recipe, people=recipe.servings, occasion=rule.occasion, factor=1.0, notes=[]
        )
    factor, notes = scale_factor(recipe, people, rule)
    ingredients = []
    for ingredient in recipe.ingredients:
        if ingredient.quantity is not None:
            quantity, unit = simplify(ingredient.quantity * factor, ingredient.unit)
            ingredient = ingredient.model_copy(update={"quantity": quantity, "unit": unit})
        ingredients.append(ingredient)
    return ScaledRecipe(
        recipe=recipe.model_copy(update={"ingredients": ingredients, "servings": people}),
        people=people,
        occasion=rule.occasion,
        factor=factor,
        notes=notes,
    )
