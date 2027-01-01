"""Everything the meals agent says. Pure functions from data to text."""

from __future__ import annotations

from collections.abc import Sequence

from alfred.agents.meals.interpret import LearnedAmount
from alfred.agents.meals.quantities import format_amount
from alfred.agents.meals.schemas import (
    Ingredient,
    Preference,
    PreferenceKind,
    RecipeDraft,
    ScaledRecipe,
    Section,
    ServingRule,
    ShoppingLine,
)

FAILED = "I had trouble with that one. Could you try it again?"

_SECTION_TITLES: dict[Section, str] = {
    Section.PRODUCE: "Produce",
    Section.MEAT_SEAFOOD: "Meat and seafood",
    Section.DAIRY_EGGS: "Dairy and eggs",
    Section.BAKERY: "Bakery",
    Section.PANTRY: "Pantry",
    Section.FROZEN: "Frozen",
    Section.HOUSEHOLD: "Household",
    Section.OTHER: "Other",
}
PREFERENCE_TITLES: dict[PreferenceKind, str] = {
    PreferenceKind.ALLERGY: "Allergic to",
    PreferenceKind.AVOID: "Avoids",
    PreferenceKind.DISLIKE: "Dislikes",
    PreferenceKind.LIKE: "Likes",
}


def _ingredient_line(ingredient: Ingredient, show_guesses: bool) -> str:
    amount = format_amount(ingredient.quantity, ingredient.unit)
    line = f"• {amount} {ingredient.item}".replace("  ", " ")
    if not amount:
        line += ", to taste"
    if show_guesses and ingredient.estimated:
        line += f' (my guess for "{ingredient.original}")'
    return line


def _recipe_body(recipe: RecipeDraft, show_guesses: bool = False) -> str:
    parts = ["\n".join(_ingredient_line(i, show_guesses) for i in recipe.ingredients)]
    if recipe.steps:
        parts.append("\n".join(f"{n}. {s}" for n, s in enumerate(recipe.steps, start=1)))
    return "\n\n".join(parts)


def _subtitle(servings: int | None, minutes: int | None) -> str:
    facts = [f"serves {servings}"] if servings else []
    facts += [f"{minutes} min"] if minutes else []
    return f" ({', '.join(facts)})" if facts else ""


def draft(recipe: RecipeDraft, lessons: Sequence[str] = ()) -> str:
    parts = [
        f"{recipe.title}{_subtitle(recipe.servings, recipe.minutes)}",
        _recipe_body(recipe, show_guesses=True),
    ]
    if recipe.warnings:
        parts.append("Please check:\n" + "\n".join(f"• {w}" for w in recipe.warnings))
    parts += lessons
    question = 'Not saved yet. Say "save", or tell me what to change.'
    if recipe.servings is None:
        question = "How many does it serve? " + question
    return "\n\n".join([*parts, question])


def lesson(learned: LearnedAmount) -> str:
    amount = format_amount(learned.quantity, learned.unit)
    return f'From now on I\'ll read a "{learned.word}" as {amount}.'


def scaled_recipe(scaled: ScaledRecipe, conflicts: Sequence[str]) -> str:
    recipe = scaled.recipe
    parts = [f"{recipe.title}{_subtitle(scaled.people, recipe.minutes)}", _recipe_body(recipe)]
    notes = [*conflicts, *scaled.notes]
    if notes:
        parts.append("\n".join(notes))
    if recipe.source_text.startswith(("http://", "https://")):
        parts.append(f"From: {recipe.source_text}")
    return "\n\n".join(parts)


def rule_line(rule: ServingRule) -> str:
    at_least = "at least " if rule.is_minimum else ""
    people = f", usually {rule.default_people} people" if rule.default_people else ""
    return (
        f"{rule.occasion.capitalize()}: {at_least}{rule.protein_lb_per_person:g} lb of protein "
        f"per person{people}"
    )


def preferences(prefs: Sequence[Preference], rules: Sequence[ServingRule]) -> str:
    lines = [
        f"• {p.person or 'Household'}: {PREFERENCE_TITLES[p.kind].lower()} {p.subject}"
        for p in prefs
    ]
    food = "\n".join(lines) or "• No food notes yet"
    sizes = "\n".join(f"• {rule_line(r)}" for r in rules)
    return f"Food notes:\n{food}\n\nServing sizes:\n{sizes}"


def shopping_list(lines: Sequence[ShoppingLine]) -> str:
    if not lines:
        return "The shopping list is empty."
    groups: dict[str, list[str]] = {}
    for line in lines:
        title = "Check you have" if line.is_staple else _SECTION_TITLES[line.section]
        groups.setdefault(title, []).append(f"• {line.text}")
    return "\n\n".join(f"{title}\n" + "\n".join(items) for title, items in groups.items())
