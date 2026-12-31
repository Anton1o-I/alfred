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
    RecipeSummary,
    ScaledRecipe,
    Section,
    ServingRule,
    ShoppingLine,
)

UNCLEAR = (
    "With recipes and shopping, I can save a recipe you type, size it for a number of people, "
    "remember foods you like or avoid, and keep the shopping list. What would you like to do?"
)
NOT_AVAILABLE = (
    "I can't do that yet. Weekly plans, photos, links and sending recipes are coming. For now "
    "I can save typed recipes, size them, and keep the shopping list."
)
NO_DRAFT = "There's no recipe waiting to be saved. Type one out and I'll put it together."
NO_CHANGE = "I couldn't tell what to change. Name the ingredient and the new amount."
DISCARDED = "OK, I didn't save it."
FAILED = "I had trouble with that one, and nothing was changed. Could you try it again?"
ALLERGY_CAUTION = (
    "I'll flag recipes that list it. I only see ingredient names, so keep checking labels."
)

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
_PREFERENCE_TITLES: dict[PreferenceKind, str] = {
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


def draft(recipe: RecipeDraft, learned: Sequence[LearnedAmount] = ()) -> str:
    parts = [
        f"{recipe.title}{_subtitle(recipe.servings, recipe.minutes)}",
        _recipe_body(recipe, show_guesses=True),
    ]
    if recipe.warnings:
        parts.append("Please check:\n" + "\n".join(f"• {w}" for w in recipe.warnings))
    parts += [_lesson(lesson) for lesson in learned]
    question = 'Not saved yet. Say "save", or tell me what to change.'
    if recipe.servings is None:
        question = "How many does it serve? " + question
    return "\n\n".join([*parts, question])


def _lesson(lesson: LearnedAmount) -> str:
    amount = format_amount(lesson.quantity, lesson.unit)
    return f'From now on I\'ll read a "{lesson.word}" as {amount}.'


def saved(recipe: RecipeDraft) -> str:
    return f"Saved {recipe.title}."


def updated(recipe: RecipeDraft, learned: Sequence[LearnedAmount]) -> str:
    parts = [f"Updated {recipe.title}.", _recipe_body(recipe)]
    parts += [_lesson(lesson) for lesson in learned]
    return "\n\n".join(parts)


def scaled_recipe(scaled: ScaledRecipe, conflicts: Sequence[str]) -> str:
    recipe = scaled.recipe
    parts = [f"{recipe.title}{_subtitle(scaled.people, recipe.minutes)}", _recipe_body(recipe)]
    notes = [*conflicts, *scaled.notes]
    if notes:
        parts.append("\n".join(notes))
    return "\n\n".join(parts)


def recipe_list(recipes: Sequence[RecipeSummary], query: str | None) -> str:
    if not recipes:
        what = f' matching "{query}"' if query else ""
        return f"No saved recipes{what} yet."
    lines = [
        f"• {r.title}{_subtitle(r.servings, r.minutes)}{', favorite' if r.favorite else ''}"
        for r in recipes
    ]
    return "Your recipes:\n" + "\n".join(lines)


def which_recipe(wanted: str | None, options: Sequence[RecipeSummary]) -> str:
    if options:
        return "Which one do you mean?\n" + "\n".join(f"• {r.title}" for r in options)
    if wanted:
        return f'I don\'t have a saved recipe called "{wanted}".'
    return "Which recipe do you mean?"


def favorite(title: str, is_favorite: bool) -> str:
    if is_favorite:
        return f"Marked {title} as a favorite."
    return f"{title} is no longer a favorite."


def deleted(title: str) -> str:
    return f"Removed {title} from your recipes."


def preference_saved(pref: Preference) -> str:
    who = pref.person or "Household"
    text = f"Noted. {who}: {_PREFERENCE_TITLES[pref.kind].lower()} {pref.subject}."
    return f"{text} {ALLERGY_CAUTION}" if pref.kind is PreferenceKind.ALLERGY else text


def preference_removed(subject: str, count: int) -> str:
    return f"Forgot the note about {subject}." if count else f"I had no note about {subject}."


def _rule_line(rule: ServingRule) -> str:
    at_least = "at least " if rule.is_minimum else ""
    people = f", usually {rule.default_people} people" if rule.default_people else ""
    return (
        f"{rule.occasion.capitalize()}: {at_least}{rule.protein_lb_per_person:g} lb of protein "
        f"per person{people}"
    )


def preferences(prefs: Sequence[Preference], rules: Sequence[ServingRule]) -> str:
    lines = [
        f"• {p.person or 'Household'}: {_PREFERENCE_TITLES[p.kind].lower()} {p.subject}"
        for p in prefs
    ]
    food = "\n".join(lines) or "• No food notes yet"
    sizes = "\n".join(f"• {_rule_line(r)}" for r in rules)
    return f"Food notes:\n{food}\n\nServing sizes:\n{sizes}"


def serving_rule_saved(rule: ServingRule) -> str:
    return f"Got it. {_rule_line(rule)}."


def added_recipe(scaled: ScaledRecipe) -> str:
    people = f" for {scaled.people}" if scaled.people else ""
    text = f"Added {scaled.recipe.title}{people} to the shopping list."
    return "\n".join([text, *scaled.notes])


def changed_items(verb: str, names: Sequence[str], missing: Sequence[str] = ()) -> str:
    parts = [f"{verb} {', '.join(names)}."] if names else []
    parts += [f"I didn't see {', '.join(missing)} on the list."] if missing else []
    return " ".join(parts)


def shopping_list(lines: Sequence[ShoppingLine]) -> str:
    if not lines:
        return "The shopping list is empty."
    groups: dict[str, list[str]] = {}
    for line in lines:
        title = "Check you have" if line.is_staple else _SECTION_TITLES[line.section]
        groups.setdefault(title, []).append(f"• {line.text}")
    return "\n\n".join(f"{title}\n" + "\n".join(items) for title, items in groups.items())
