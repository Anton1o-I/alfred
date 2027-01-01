"""The fixed vocabulary of a turn: the skills, and how it can end."""

from __future__ import annotations

from enum import StrEnum


class SkillName(StrEnum):
    SAVE_RECIPE = "save-recipe"
    SAVED_RECIPES = "saved-recipes"
    SHOPPING_LIST = "shopping-list"
    FOOD_RULES = "food-rules"


class Outcome(StrEnum):
    DONE = "done"
    DRAFTED = "drafted"  # a recipe is waiting for approval
    NEEDS_INPUT = "needs_input"  # something else is waiting for a yes
    PARTIAL = "partial"  # something asked for didn't get done
    ANSWERED = "answered"  # nothing changed
    ERROR = "error"
