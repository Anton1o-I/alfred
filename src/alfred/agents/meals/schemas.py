"""Data shapes shared by the meals tools, workflow and MCP server."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, Field

from scaffold.routing.typed_models import ModelReply


class Section(StrEnum):
    """Store sections, in the order the shopping list shows them."""

    PRODUCE = "produce"
    MEAT_SEAFOOD = "meat_seafood"
    DAIRY_EGGS = "dairy_eggs"
    BAKERY = "bakery"
    PANTRY = "pantry"
    FROZEN = "frozen"
    HOUSEHOLD = "household"
    OTHER = "other"


class PreferenceKind(StrEnum):
    ALLERGY = "allergy"
    AVOID = "avoid"
    DISLIKE = "dislike"
    LIKE = "like"


class Ingredient(BaseModel):
    original: str = Field(description="The cook's own words for this ingredient.")
    item: str = Field(description="What to buy, without amount or preparation.")
    quantity: float | None = Field(default=None, ge=0, description="Null means to taste.")
    unit: str = Field(default="", description="Empty for things counted one by one.")
    estimated: bool = Field(default=False, description="True if the amount is a guess.")
    is_protein: bool = Field(default=False, description="True for the main protein of the dish.")
    section: Section = Section.OTHER


class RecipeDraft(BaseModel):
    title: str = Field(min_length=1)
    servings: int | None = Field(default=None, ge=1)
    minutes: int | None = Field(default=None, ge=1)
    ingredients: list[Ingredient]
    steps: list[str]
    source_text: str = Field(default="", description="The recipe as first written.")
    warnings: list[str] = Field(
        default_factory=list, description="Things to check before saving. Not stored."
    )


class Recipe(RecipeDraft):
    id: str
    favorite: bool = False


class RecipeSummary(BaseModel):
    id: str
    title: str
    servings: int | None
    minutes: int | None
    favorite: bool


class ScaledRecipe(BaseModel):
    recipe: Recipe = Field(description="The recipe with amounts already scaled.")
    people: int | None
    occasion: str
    factor: float
    notes: list[str]


class Preference(BaseModel):
    kind: PreferenceKind
    subject: str
    person: str = Field(default="", description="Empty for the whole household.")


class ServingRule(BaseModel):
    occasion: str
    protein_lb_per_person: float = Field(gt=0, le=5)
    is_minimum: bool = False
    default_people: int | None = Field(default=None, ge=1, le=500)


class ShoppingItem(BaseModel):
    item: str
    quantity: float | None = Field(default=None, ge=0)
    unit: str = ""
    section: Section = Section.OTHER


class NeededItem(ModelReply, ShoppingItem):
    """An item as the model fills it in, with the store section mandatory."""


class ShoppingLine(ShoppingItem):
    """One line of the finished list, after merging."""

    text: str = Field(description="Ready to display, e.g. '2 lb chicken thigh'.")
    is_staple: bool = Field(description="Probably in the kitchen already.")
