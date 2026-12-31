from __future__ import annotations

import pytest

from alfred.agents.meals.schemas import Ingredient, Recipe, ServingRule
from alfred.agents.meals.servings import scale, scale_factor

HOME = ServingRule(occasion="home", protein_lb_per_person=0.33)
PARTY = ServingRule(occasion="party", protein_lb_per_person=0.5, is_minimum=True)


def _recipe(*ingredients: Ingredient, servings: int | None = 6) -> Recipe:
    return Recipe(
        id="stew", title="Stew", servings=servings, ingredients=list(ingredients), steps=[]
    )


def _chicken(pounds: float, item: str = "chicken thighs") -> Ingredient:
    return Ingredient(original=item, item=item, quantity=pounds, unit="lb", is_protein=True)


PAPRIKA = Ingredient(original="2 tsp paprika", item="paprika", quantity=2, unit="tsp")


def test_home_hits_the_target_weight() -> None:
    factor, _ = scale_factor(_recipe(_chicken(2.5)), 4, HOME)
    assert factor == pytest.approx(4 * 0.33 / 2.5)


def test_party_uses_the_protein_minimum() -> None:
    assert scale_factor(_recipe(_chicken(2.5)), 12, PARTY)[0] == pytest.approx(2.4)


def test_party_never_goes_below_plain_headcount() -> None:
    # Already 1 lb each, so the minimum alone would halve the recipe.
    assert scale_factor(_recipe(_chicken(6)), 12, PARTY)[0] == pytest.approx(2)


def test_everything_scales_together() -> None:
    scaled = scale(_recipe(_chicken(3), PAPRIKA), 12, PARTY)
    chicken, paprika = scaled.recipe.ingredients
    assert (chicken.quantity, chicken.unit) == (6, "lb")
    assert (paprika.quantity, paprika.unit) == (pytest.approx(4 / 3), "tbsp")


def test_a_little_bacon_does_not_drive_the_size() -> None:
    assert scale_factor(_recipe(_chicken(0.25, "bacon"), servings=4), 8, PARTY)[0] == 2


def test_no_protein_scales_by_headcount() -> None:
    assert scale_factor(_recipe(PAPRIKA), 3, HOME)[0] == 0.5


def test_unknown_servings_and_no_protein_is_left_alone_and_said() -> None:
    factor, notes = scale_factor(_recipe(PAPRIKA, servings=None), 3, HOME)
    assert factor == 1
    assert "left it as written" in notes[0]


def test_bone_in_is_mentioned() -> None:
    _, notes = scale_factor(_recipe(_chicken(2, "chicken drumsticks")), 4, HOME)
    assert any("bones" in n for n in notes)


def test_no_people_given_keeps_the_recipe_as_written() -> None:
    assert scale(_recipe(_chicken(2.5)), None, HOME).factor == 1
