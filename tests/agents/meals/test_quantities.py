from __future__ import annotations

import pytest

from alfred.agents.meals.quantities import (
    format_amount,
    item_key,
    merge_items,
    read_amount,
    simplify,
)
from alfred.agents.meals.schemas import Section, ShoppingItem


@pytest.mark.parametrize(
    ("text", "quantity", "unit", "estimated"),
    [
        ("couple pounds of chicken thighs", 2, "lb", False),
        ("a pound and a half of ground beef", 1.5, "lb", False),
        ("two and a half cups rice", 2.5, "cup", False),
        ("2 1/2 lbs chicken", 2.5, "lb", False),
        ("1-1/2 cups flour", 1.5, "cup", False),
        ("½ cup milk", 0.5, "cup", False),
        ("1/2lb beef", 0.5, "lb", False),
        ("3-4 carrots", 4, "", True),
        ("half a dozen eggs", 6, "", False),
        ("1 (14 oz) can tomatoes", 1, "can", False),
        ("1 T soy sauce", 1, "tbsp", False),
        ("1 t soy sauce", 1, "tsp", False),
        ("about 1 cup rice", 1, "cup", True),
        ("a good glug of olive oil", 2, "tbsp", True),
        ("2 glugs oil", 4, "tbsp", True),
        ("splash of vinegar", 1, "tbsp", True),
        ("butter the size of an egg", 4, "tbsp", True),
    ],
)
def test_read_amount(text: str, quantity: float, unit: str, estimated: bool) -> None:
    amount = read_amount(text)
    assert amount is not None
    assert (amount.quantity, amount.unit, amount.estimated) == (quantity, unit, estimated)


@pytest.mark.parametrize("text", ["salt to taste", "some cumin", "1 tbsp + 1 tsp paprika", ""])
def test_unclear_amounts_are_left_to_the_model(text: str) -> None:
    assert read_amount(text) is None


def test_household_meaning_wins() -> None:
    amount = read_amount("2 glugs oil", {"glug": (1, "tbsp")})
    assert amount is not None
    assert (amount.quantity, amount.unit) == (2, "tbsp")


def test_item_key_ignores_prep_and_plurals() -> None:
    assert item_key("Onions, finely chopped") == item_key("chopped onion") == "onion"
    assert item_key("chicken thighs") != item_key("chicken breasts")


def test_merge_converts_within_a_kind_and_keeps_the_rest_apart() -> None:
    merged = merge_items(
        [
            ShoppingItem(item="milk", quantity=1, unit="cup"),
            ShoppingItem(item="milk", quantity=8, unit="tbsp", section=Section.DAIRY_EGGS),
            ShoppingItem(item="onions", quantity=2),
            ShoppingItem(item="onion", quantity=1, unit="cup"),
        ]
    )
    amounts = [(i.item, i.quantity, i.unit) for i in merged]
    assert amounts == [("milk", 1.5, "cup"), ("onion", 2, ""), ("onion", 1, "cup")]
    assert merged[0].section is Section.DAIRY_EGGS


def test_merge_drops_a_bare_mention_only_when_an_amount_exists() -> None:
    bare = ShoppingItem(item="milk")
    assert [i.quantity for i in merge_items([bare])] == [None]
    assert [i.quantity for i in merge_items([bare, ShoppingItem(item="milk", quantity=2)])] == [2]


def test_counted_things_round_up_to_buy() -> None:
    assert merge_items([ShoppingItem(item="carrot", quantity=7.2)])[0].quantity == 8


def test_simplify_and_format() -> None:
    assert simplify(6, "tsp") == (2, "tbsp")
    assert simplify(20, "oz") == (1.25, "lb")
    assert format_amount(1.5, "cup") == "1 1/2 cups"
    assert format_amount(0.99, "cup") == "1 cup"
    assert format_amount(1 / 16, "tsp") == "a pinch of"
    assert format_amount(None, "") == ""
