"""What a message can ask the meals agent to do, and how the turn can end."""

from __future__ import annotations

from enum import StrEnum


class MealAction(StrEnum):
    NEW_RECIPE = "new_recipe"
    APPROVE_DRAFT = "approve_draft"
    REVISE = "revise"
    DISCARD_DRAFT = "discard_draft"
    SHOW_RECIPE = "show_recipe"
    FIND_RECIPES = "find_recipes"
    FAVORITE = "favorite"
    UNFAVORITE = "unfavorite"
    DELETE_RECIPE = "delete_recipe"
    SET_PREFERENCE = "set_preference"
    REMOVE_PREFERENCE = "remove_preference"
    SHOW_PREFERENCES = "show_preferences"
    SET_SERVING_RULE = "set_serving_rule"
    ADD_RECIPE_TO_LIST = "add_recipe_to_list"
    ADD_ITEMS = "add_items"
    CHECK_ITEMS = "check_items"
    REMOVE_ITEMS = "remove_items"
    SHOW_LIST = "show_list"
    NOT_AVAILABLE = "not_available"
    UNCLEAR = "unclear"


class Outcome(StrEnum):
    DONE = "done"
    DRAFTED = "drafted"  # a recipe is waiting for approval
    NEEDS_INPUT = "needs_input"
    NOT_AVAILABLE = "not_available"
    ERROR = "error"
