"""Pure amount handling: read, convert, scale, merge and format.

Amounts written as numbers, and common vague words like "glug", are read here
instead of by the model, so the same words always mean the same amount.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from fractions import Fraction

from alfred.agents.meals.schemas import Section, ShoppingItem

TSP, TBSP, CUP, OZ, LB = "tsp", "tbsp", "cup", "oz", "lb"

# unit -> size in the base unit (tsp for volume, oz for weight)
_VOLUME: dict[str, float] = {
    TSP: 1, TBSP: 3, "fl oz": 6, CUP: 48, "pint": 96, "quart": 192, "gallon": 768,
    "ml": 0.202884, "l": 202.884,
}  # fmt: skip
_WEIGHT: dict[str, float] = {OZ: 1, LB: 16, "g": 0.035274, "kg": 35.274}

_ALIASES: dict[str, str] = {
    "teaspoon": TSP, "tablespoon": TBSP, "tbs": TBSP, "tbl": TBSP, "c": CUP,
    "ounce": OZ, "pound": LB, "pt": "pint", "qt": "quart", "gal": "gallon",
    "milliliter": "ml", "millilitre": "ml", "liter": "l", "litre": "l",
    "gram": "g", "gr": "g", "kilogram": "kg", "kilo": "kg", "pkg": "package",
    "unit": "", "each": "", "whole": "", "count": "", "item": "",
}  # fmt: skip
_COUNTED_UNITS = frozenset(
    {"clove", "can", "bunch", "head", "slice", "stick", "package", "packet", "jar",
     "sprig", "stalk", "bag", "box", "bottle", "loaf", "roll"}
)  # fmt: skip

# What a vague word is worth, unless the household has said otherwise.
DEFAULT_VAGUE_AMOUNTS: dict[str, tuple[float, str]] = {
    "glug": (2, TBSP),
    "splash": (1, TBSP),
    "drizzle": (1, TBSP),
    "dollop": (2, TBSP),
    "knob": (1, TBSP),
    "handful": (0.25, CUP),
    "pinch": (1 / 16, TSP),
    "dash": (1 / 8, TSP),
    "touch": (1 / 4, TSP),
    "bit": (1 / 2, TSP),
    "little": (1, TSP),
}

NUMBER_WORDS: dict[str, float] = {
    "a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12,
    "dozen": 12, "half": 0.5, "quarter": 0.25, "couple": 2, "few": 3, "several": 4,
}  # fmt: skip
_APPROXIMATE_COUNTS = frozenset({"few", "several"})
_UNICODE_FRACTIONS = {
    "½": "1/2", "⅓": "1/3", "⅔": "2/3", "¼": "1/4", "¾": "3/4", "⅛": "1/8", "⅜": "3/8",
    "⅝": "5/8", "⅞": "7/8",
}  # fmt: skip

_NUM = r"(?:\d+\s+\d+/\d+|\d+/\d+|\d*\.\d+|\d+)"
_NUMBER_RE = re.compile(rf"^({_NUM})(?:\s*(?:-|to|or)\s*({_NUM}))?(?!\d)\s*")
_WORD_RE = re.compile(r"^([A-Za-z]+)\.?(?![A-Za-z])\s*")
_HEDGE_RE = re.compile(r"^(?:about|around|roughly|approximately|approx\.?|maybe|~)\s*", re.I)
_AND_FRACTION_RE = re.compile(r"^and\s+(?:a\s+|one\s+)?(half|quarter)\b\s*", re.I)
# Old recipe cards measure butter this way.
_SIZE_OF_RE = re.compile(r"\bsize of an? (egg|walnut)\b", re.I)
_SIZE_OF_TBSP = {"egg": 4.0, "walnut": 2.0}
_PARENTHETICAL_RE = re.compile(r"^\([^)]*\)\s*")
_SIZE_WORDS = frozenset(
    {"good", "big", "large", "medium", "small", "heaping", "generous", "healthy", "scant",
     "nice", "level", "rounded", "tiny"}
)  # fmt: skip
_PREP_WORDS = frozenset(
    {"fresh", "chopped", "diced", "minced", "sliced", "grated", "shredded", "large", "medium",
     "small", "finely", "roughly", "freshly", "peeled", "crushed", "melted",
     "softened"}
)  # fmt: skip


@dataclass(frozen=True)
class Amount:
    quantity: float
    unit: str
    estimated: bool = False
    vague_word: str | None = None
    count: float = 1  # how many of the vague word, e.g. 2 in "2 glugs"


def singular(word: str) -> str:
    """Good-enough English singular for food words."""
    irregular = {"leaves": "leaf", "loaves": "loaf", "halves": "half", "pinches": "pinch",
                 "dashes": "dash", "splashes": "splash", "touches": "touch",
                 "bunches": "bunch", "radishes": "radish", "peaches": "peach",
                 "boxes": "box"}  # fmt: skip
    if word in irregular:
        return irregular[word]
    if word.endswith("ies") and len(word) > 4:
        return word[:-3] + "y"
    if word.endswith("oes"):
        return word[:-2]
    if word.endswith("s") and not word.endswith(("ss", "us", "is")):
        return word[:-1]
    return word


def normalize_unit(unit: str) -> str:
    """Canonical spelling of a unit. Unknown units come back lower-cased."""
    raw = unit.strip().rstrip(".")
    if raw == "T":
        return TBSP
    if raw == "t":
        return TSP
    word = singular(raw.lower())
    return _ALIASES.get(word, word)


def is_known_unit(unit: str) -> bool:
    return unit == "" or unit in _VOLUME or unit in _WEIGHT or unit in _COUNTED_UNITS


def _to_float(text: str) -> float | None:
    try:
        return float(sum(Fraction(part) for part in text.split()))
    except (ValueError, ZeroDivisionError):
        return None


def _take_number(text: str) -> tuple[float | None, bool, str]:
    """Read a leading number. Returns (value, is_approximate, remaining text)."""
    if m := _NUMBER_RE.match(text):
        rest = text[m.end() :]
        low, high = _to_float(m.group(1)), _to_float(m.group(2) or "")
        if low is None or not high:
            return low, False, rest
        if high < low:  # "1-1/2 cups" means one and a half
            return low + high, False, rest
        return high, True, rest  # for "3-4 carrots" plan for the larger amount
    value, approximate = None, False
    while m := _WORD_RE.match(text):
        word = m.group(1).lower()
        if word == "of" and value is not None:
            text = text[m.end() :]
            continue
        if word not in NUMBER_WORDS:
            break
        # "a couple" is 2, "half a" is 0.5, "half a dozen" is 6
        value = (1 if value is None else value) * NUMBER_WORDS[word]
        approximate = approximate or word in _APPROXIMATE_COUNTS
        text = text[m.end() :]
    if value is not None:
        extra, text = _take_and_fraction(text)
        value += extra
    return value, approximate, text


def _take_and_fraction(text: str) -> tuple[float, str]:
    """Read a leading "and a half"."""
    if m := _AND_FRACTION_RE.match(text):
        return NUMBER_WORDS[m.group(1).lower()], text[m.end() :]
    return 0, text


def read_amount(
    text: str, vague_amounts: Mapping[str, tuple[float, str]] | None = None
) -> Amount | None:
    """Read the amount at the start of an ingredient line, or None if unclear."""
    vague = {**DEFAULT_VAGUE_AMOUNTS, **(vague_amounts or {})}
    for symbol, plain in _UNICODE_FRACTIONS.items():
        text = text.replace(symbol, f" {plain}")
    text = text.replace("–", "-").replace("—", "-").strip().lstrip("-•* ").strip()
    hedge = _HEDGE_RE.match(text)
    if hedge:
        text = text[hedge.end() :]

    if m := _SIZE_OF_RE.search(text):
        return Amount(_SIZE_OF_TBSP[m.group(1).lower()], TBSP, estimated=True)

    number, approximate, rest = _take_number(text)
    estimated = approximate or hedge is not None
    rest = _PARENTHETICAL_RE.sub("", rest)

    while m := _WORD_RE.match(rest):
        word = singular(m.group(1).lower())
        if word in vague:
            per_word, unit = vague[word]
            count = 1.0 if number is None else number
            return Amount(count * per_word, unit, True, vague_word=word, count=count)
        if word not in _SIZE_WORDS:
            unit = normalize_unit(m.group(1))
            if number is not None and is_known_unit(unit):
                if rest[m.end() :].lstrip().startswith("+"):
                    return None  # "1 tbsp + 1 tsp": let the model add it up
                extra, _ = _take_and_fraction(rest[m.end() :])
                return Amount(number + extra, unit, estimated)
            break
        rest = rest[m.end() :]
    return None if number is None else Amount(number, "", estimated)


def item_key(name: str) -> str:
    """Name used to decide that two ingredients are the same thing."""
    name = re.sub(r"\([^)]*\)", " ", name.lower()).split(",")[0]
    words = [w for w in re.findall(r"[^\W\d_][\w'-]*", name) if w not in _PREP_WORDS]
    if not words:
        return name.strip()
    return " ".join([*words[:-1], singular(words[-1])])


def _family(unit: str) -> Mapping[str, float] | None:
    if unit in _VOLUME:
        return _VOLUME
    return _WEIGHT if unit in _WEIGHT else None


def pounds(quantity: float | None, unit: str) -> float | None:
    """Weight in pounds, or None if this isn't a weight."""
    if quantity is None or unit not in _WEIGHT:
        return None
    return quantity * _WEIGHT[unit] / _WEIGHT[LB]


def simplify(quantity: float, unit: str) -> tuple[float, str]:
    """Express an amount in the unit a cook would use for its size."""
    if unit in _VOLUME:
        tsp = quantity * _VOLUME[unit]
        best = TSP if tsp < 3 else TBSP if tsp < 12 else CUP
        return tsp / _VOLUME[best], best
    if unit in _WEIGHT:
        oz = quantity * _WEIGHT[unit]
        best = OZ if oz < 12 else LB
        return oz / _WEIGHT[best], best
    return quantity, unit


_NICE_FRACTIONS = [Fraction(0), *(Fraction(n, d) for n, d in
    [(1, 8), (1, 4), (1, 3), (1, 2), (2, 3), (3, 4)]), Fraction(1)]  # fmt: skip


def _fraction_text(value: float) -> str:
    whole = math.floor(value)
    nearest = min(_NICE_FRACTIONS, key=lambda f: abs(float(f) - (value - whole)))
    if nearest == 1:
        whole, nearest = whole + 1, Fraction(0)
    if not nearest:
        return str(whole)
    return f"{whole} {nearest}" if whole else str(nearest)


def format_amount(quantity: float | None, unit: str) -> str:
    """'1 1/2 cups', '1.3 lb', 'a pinch', or '' when there is no amount."""
    if quantity is None:
        return ""
    if unit == TSP and quantity < 0.1:
        return "a pinch of"
    if unit in _WEIGHT:
        return f"{quantity:.1f}".removesuffix(".0") + f" {unit}"
    if quantity < 1 / 16:
        return f"{quantity:.2g} {unit}".strip()
    number = _fraction_text(quantity)
    takes_plural = unit == CUP or unit in _COUNTED_UNITS
    plural = {"bunch": "bunches", "box": "boxes", "loaf": "loaves"}.get(unit, f"{unit}s")
    return f"{number} {plural if takes_plural and quantity > 1 else unit}".strip()


def merge_items(items: Iterable[ShoppingItem]) -> list[ShoppingItem]:
    """Add up matching items. Amounts that can't be converted stay separate."""
    merged: dict[tuple[str, object], ShoppingItem] = {}
    for entry in items:
        unit = normalize_unit(entry.unit)
        family = _family(unit)
        name = item_key(entry.item)
        kind = "none" if entry.quantity is None else unit if family is None else id(family)
        key = (name, kind)
        existing = merged.get(key)
        if existing is None:
            merged[key] = entry.model_copy(update={"item": name, "unit": unit})
            continue
        if entry.quantity is not None and existing.quantity is not None:
            ratio = family[unit] / family[existing.unit] if family else 1
            existing.quantity += entry.quantity * ratio
        if existing.section is Section.OTHER:
            existing.section = entry.section

    amounted = {name for name, kind in merged if kind != "none"}
    result = []
    for (name, kind), entry in merged.items():
        if kind == "none" and name in amounted:
            continue  # "milk" adds nothing next to "2 cups milk"
        if entry.quantity is not None:
            entry.quantity, entry.unit = simplify(entry.quantity, entry.unit)
            if _family(entry.unit) is None:
                entry.quantity = math.ceil(entry.quantity - 0.05)  # can't buy 7.2 carrots
        result.append(entry)
    return result
