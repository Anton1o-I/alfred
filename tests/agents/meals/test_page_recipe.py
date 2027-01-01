"""Reading the recipe data a page publishes."""

from __future__ import annotations

import json

import pytest

from alfred.agents.meals.page_recipe import links_in, parse_recipe
from scaffold.integrations.web_page import PageError

URL = "https://example.com/rice"


def _page(**recipe: object) -> str:
    data = {"@context": "https://schema.org", "@type": "Recipe", "name": "Rice", **recipe}
    return f'<html><script type="application/ld+json">{json.dumps(data)}</script></html>'


def test_reads_the_published_recipe() -> None:
    steps = [{"@type": "HowToStep", "text": "Boil  it."}, {"@type": "HowToStep", "text": "Rest."}]
    page = _page(
        recipeIngredient=["▢ 2 cups rice", "½ tsp salt"],
        recipeYield=["4", "4 bowls"],
        totalTime="PT1H10M",
        recipeInstructions=steps,
    )
    recipe = parse_recipe(page, URL)
    assert recipe.ingredients == ["2 cups rice", "½ tsp salt"]
    assert (recipe.title, recipe.servings, recipe.minutes) == ("Rice", 4, 70)
    assert recipe.steps == ["Boil it.", "Rest."]


def test_missing_parts_stay_empty() -> None:
    recipe = parse_recipe(_page(recipeIngredient=["1 egg"]), URL)
    assert (recipe.servings, recipe.minutes, recipe.steps) == (None, None, [])


@pytest.mark.parametrize("html", ["", "<p>We love pancakes.</p>", _page(recipeIngredient=[])])
def test_no_recipe_is_an_error_and_not_a_guess(html: str) -> None:
    with pytest.raises(PageError, match="no recipe"):
        parse_recipe(html, URL)


def test_links_lose_the_punctuation_around_them() -> None:
    text = "Try this (https://a.com/b-c) or https://d.com/e?f=1, ok? not.a/link"
    assert links_in(text) == ["https://a.com/b-c", "https://d.com/e?f=1"]
