"""The code around the model: checks, splits, corrections."""

from __future__ import annotations

from typing import Any

import pytest

from alfred.agents.meals.household import HouseholdRules, MealsConfig, find_conflicts
from alfred.agents.meals.interpret import (
    IngredientChange,
    NotInMessageError,
    Outline,
    ParsedIngredient,
    ParsedIngredients,
    RecipeInterpreter,
    Revision,
    keep_requested,
    leftover_text,
    split_phrase,
    to_ingredient,
)
from alfred.agents.meals.page_recipe import PageRecipe
from alfred.agents.meals.schemas import Ingredient, Preference, PreferenceKind, RecipeDraft
from scaffold.routing.clients import LiteLLMClient
from scaffold.storage.database import Database


class _Canned:
    """Stands in for a TypedPrompt."""

    def __init__(self, *answers: Any) -> None:
        self._answers = list(answers)

    async def run(self, text: str, usage: object = None) -> Any:  # noqa: ARG002
        return self._answers.pop(0)


@pytest.fixture
async def rules():
    db = Database(":memory:")
    await db.initialize()
    yield HouseholdRules(db, MealsConfig(serving_rules=[]))
    await db.close()


@pytest.fixture
def interpreter(rules: HouseholdRules) -> RecipeInterpreter:
    client = LiteLLMClient(base_url="http://localhost:1", api_key="unused")
    return RecipeInterpreter(client, rules)


def test_split_phrase() -> None:
    assert split_phrase("3 carrots, a good handful of celery") == [
        "3 carrots",
        "a good handful of celery",
    ]
    assert split_phrase("1 onion, diced") == ["1 onion, diced"]
    assert split_phrase("salt") == ["salt"]


def test_code_reads_the_amount_over_the_model() -> None:
    wrong = ParsedIngredient(item="chicken thighs", quantity=1.5, unit="pounds", estimated=True)
    ingredient = to_ingredient("couple pounds of chicken thighs", wrong, {})
    assert (ingredient.quantity, ingredient.unit, ingredient.estimated) == (2, "lb", False)


def test_leftover_text_ignores_requests_and_finds_lost_lines() -> None:
    source = "Save this recipe please: rice.\n1 cup rice\nLet it rest covered ten minutes."
    assert leftover_text(source, ["rice", "1 cup rice"]) == ["Let it rest covered ten minutes."]


async def test_lost_steps_are_recovered(interpreter: RecipeInterpreter) -> None:
    interpreter._outline = _Canned(Outline(title="Rice", ingredients=["1 cup rice"], steps=[]))
    interpreter._ingredients = _Canned(
        ParsedIngredients(ingredients=[ParsedIngredient(item="rice")])
    )
    draft = await interpreter.interpret("Rice\n1 cup rice\nBoil gently until tender, then rest.")
    assert draft.steps == ["Boil gently until tender, then rest."]


async def test_invented_ingredients_are_refused(interpreter: RecipeInterpreter) -> None:
    invented = Outline(title="Rice", ingredients=["1 cup rice", "1 tsp saffron"], steps=["Boil"])
    interpreter._outline = _Canned(invented, invented)
    with pytest.raises(NotInMessageError):
        await interpreter.interpret("Rice. 1 cup rice. Boil")


async def test_a_page_keeps_its_own_lines(interpreter: RecipeInterpreter) -> None:
    line = "½ teaspoon salt, 1 pinch sugar"
    page = PageRecipe(title="Rice", servings=4, minutes=None, ingredients=[line], steps=[])
    interpreter._ingredients = _Canned(
        ParsedIngredients(ingredients=[ParsedIngredient(item="salt", quantity=9, unit="cup")])
    )
    draft = await interpreter.from_page(page, "https://example.com")
    assert [(i.original, i.quantity, i.unit) for i in draft.ingredients] == [(line, 0.5, "tsp")]
    assert draft.warnings == ["The page didn't list any cooking steps."]


async def test_wrong_ingredient_count_is_retried_one_by_one(
    interpreter: RecipeInterpreter,
) -> None:
    rice, salt = ParsedIngredient(item="rice"), ParsedIngredient(item="salt")
    interpreter._ingredients = _Canned(
        ParsedIngredients(ingredients=[rice]),
        ParsedIngredients(ingredients=[rice]),
        ParsedIngredients(ingredients=[salt]),
    )
    result = await interpreter._read_ingredients("Rice", ["1 cup rice", "salt"])
    assert [i.item for i in result] == ["rice", "salt"]


def _oil_draft() -> RecipeDraft:
    oil = Ingredient(original="2 glugs of oil", item="oil", quantity=4, unit="tbsp", estimated=True)
    return RecipeDraft(title="Rice", ingredients=[oil], steps=["Boil"])


async def test_correcting_a_vague_word_teaches_it(interpreter: RecipeInterpreter) -> None:
    interpreter._revise = _Canned(Revision(changes=[IngredientChange(line=1, new_amount="2 tbsp")]))
    revised, learned = await interpreter.revise(_oil_draft(), "make the oil 2 tbsp")
    assert (revised.ingredients[0].quantity, revised.ingredients[0].estimated) == (2, False)
    assert [(x.word, x.quantity, x.unit) for x in learned] == [("glug", 1, "tbsp")]


async def test_bare_number_only_sets_servings(interpreter: RecipeInterpreter) -> None:
    interpreter._revise = _Canned()  # would raise if the model were asked
    revised, _ = await interpreter.revise(_oil_draft(), "6")
    assert revised.servings == 6
    assert revised.ingredients == _oil_draft().ingredients


async def test_out_of_range_line_is_ignored(interpreter: RecipeInterpreter) -> None:
    interpreter._revise = _Canned(Revision(changes=[IngredientChange(line=9, remove=True)]))
    revised, _ = await interpreter.revise(_oil_draft(), "drop the ninth one")
    assert len(revised.ingredients) == 1


@pytest.mark.parametrize(
    ("subject", "item", "clashes"),
    [
        ("walnuts", "chopped walnuts", True),
        ("nuts", "almond flour", True),
        ("dairy", "unsalted butter", True),
        ("shellfish", "shrimp", True),
        ("nuts", "nutmeg", False),
        ("fish", "chicken", False),
    ],
)
def test_allergy_matching(subject: str, item: str, clashes: bool) -> None:
    preference = Preference(kind=PreferenceKind.ALLERGY, subject=subject, person="Sam")
    found = find_conflicts([Ingredient(original=item, item=item)], [preference])
    assert bool(found) is clashes


def test_dislikes_are_not_flagged() -> None:
    preference = Preference(kind=PreferenceKind.DISLIKE, subject="olives")
    assert find_conflicts([Ingredient(original="olives", item="olives")], [preference]) == []


@pytest.mark.parametrize(
    ("request_text", "change", "kept"),
    [
        ("it serves 4", IngredientChange(line=1, new_amount="4", new_item="not given"), False),
        ("add more salt", IngredientChange(line=1, remove=True), False),
        ("make the oil 1 cup", IngredientChange(line=1, new_amount="1 cup"), True),
        ("a glug is 1 tbsp", IngredientChange(line=1, new_amount="1 tbsp"), True),
        ("no, it was 3 cups", IngredientChange(line=1, new_amount="3 cups"), True),
    ],
)
def test_only_requested_changes_survive(
    request_text: str, change: IngredientChange, kept: bool
) -> None:
    result = keep_requested(Revision(changes=[change]), _oil_draft(), request_text)
    assert bool(result.changes) is kept


def test_invented_text_is_rejected() -> None:
    invented = Revision(
        steps=["Boil", "Garnish with saffron"], title="Fancy Rice", added_ingredients=["saffron"]
    )
    result = keep_requested(invented, _oil_draft(), "make the oil 1 cup")
    assert (result.steps, result.title, result.added_ingredients) == (None, None, [])
