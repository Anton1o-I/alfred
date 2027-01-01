"""Turns a cook's own words into a structured recipe draft.

The model decides which words are ingredients and which are steps. Code then
checks that those words really are in the text, reads the amounts it can, and
flags whatever was left out, because the local model sometimes drops the steps
or changes an amount.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field

from alfred.agents.meals.household import HouseholdRules, find_conflicts
from alfred.agents.meals.page_recipe import PageRecipe
from alfred.agents.meals.quantities import (
    NUMBER_WORDS,
    Amount,
    is_known_unit,
    normalize_unit,
    read_amount,
    singular,
)
from alfred.agents.meals.schemas import Ingredient, RecipeDraft, Section
from alfred.prompts import load_prompt
from scaffold.routing.typed_models import ModelReply, TypedPrompt

if TYPE_CHECKING:
    from scaffold.routing.clients import LiteLLMClient

# Alfred keeps one local model loaded at a time, so every meals step uses this one.
MEALS_MODEL = "local-strong"

# Keeps each model call well inside the local model's 8k-token window.
_BATCH_SIZE = 10
# Leftover text shorter than this is filler like "save this recipe:".
_MIN_LEFTOVER_WORDS = 4
_SMALL_WORDS = frozenset({"a", "an", "and", "of", "the", "or", "to", "with", "in", "for", "good"})
_SERVINGS_ANSWER_RE = re.compile(
    r"^\W*(?:it\s+)?(?:about|around|serves|feeds|for)?\s*(\d{1,3})(?:\s+(?:people|servings))?\W*$",
    re.I,
)
_WORD_RE = re.compile(r"[^\W_]+(?:/\d+)?")
_REQUEST_WORDS = frozenset(
    {"save", "this", "recipe", "please", "add", "new", "my", "a", "the", "for", "it", "and",
     "with", "then", "here", "is", "s", "ingredients", "directions", "instructions", "steps",
     "method", "serves", "servings", "makes", "feeds", "minutes", "total"}
)  # fmt: skip


class NotInMessageError(Exception):
    """The message doesn't contain the recipe the model says it does."""


class Outline(ModelReply):
    title: str = Field(min_length=1)
    servings: int | None = None
    minutes: int | None = None
    ingredients: list[str]
    steps: list[str]


class ParsedIngredient(ModelReply):
    item: str = Field(min_length=1)
    quantity: float | None = Field(default=None, ge=0)
    unit: str = ""
    estimated: bool = False
    is_protein: bool = False
    section: Section = Section.OTHER


class ParsedIngredients(ModelReply):
    ingredients: list[ParsedIngredient]


class IngredientChange(ModelReply):
    line: int = Field(ge=1)
    new_amount: str | None = None
    new_item: str | None = None
    remove: bool = False


class Revision(ModelReply):
    changes: list[IngredientChange] = []
    added_ingredients: list[str] = []
    steps: list[str] | None = None
    title: str | None = None
    servings: int | None = Field(default=None, ge=1)
    minutes: int | None = Field(default=None, ge=1)


class LearnedAmount(BaseModel):
    """A vague word whose meaning the cook just corrected."""

    word: str
    quantity: float
    unit: str


def servings_answer(draft: RecipeDraft, message: str) -> int | None:
    """The number in a bare answer to "How many does it serve?"."""
    answer = _SERVINGS_ANSWER_RE.match(message)
    return int(answer[1]) or None if draft.servings is None and answer else None


def _words(text: str) -> list[str]:
    return _WORD_RE.findall(text.lower())


def leftover_text(source: str, quotes: Iterable[str]) -> list[str]:
    """Lines or sentences of the source that no quote accounts for."""
    covered = {w for q in quotes for w in _words(q)} | _REQUEST_WORDS
    leftovers = []
    for part in re.split(r"\n+|(?<=[.!?])\s+", source):
        missing = [w for w in _words(part) if w not in covered]
        if len(missing) >= _MIN_LEFTOVER_WORDS:
            leftovers.append(part.strip())
    return leftovers


def is_quoted(quote: str, source: str) -> bool:
    """True if every word of the quote appears in the source."""
    return set(_words(quote)) <= set(_words(source))


def split_phrase(phrase: str) -> list[str]:
    """Split "3 carrots, a handful of celery" in two. "1 onion, diced" stays whole."""
    parts = [phrase]
    for piece in re.split(r",\s+(?:and\s+)?", phrase)[1:]:
        if read_amount(piece) is None:
            continue
        head, _, _ = parts[-1].rpartition(piece)
        parts[-1:] = [re.sub(r",\s*(?:and\s*)?$", "", head), parts[-1][len(head) :]]
    return parts


def to_ingredient(
    phrase: str, parsed: ParsedIngredient, vague: Mapping[str, tuple[float, str]]
) -> Ingredient:
    """Combine the model's reading with the amount read by code, which wins."""
    fields = parsed.model_dump()
    fields["unit"] = normalize_unit(parsed.unit)
    amount = read_amount(phrase, vague)
    if amount is not None:
        fields |= {
            "quantity": amount.quantity, "unit": amount.unit, "estimated": amount.estimated
        }  # fmt: skip
    elif not is_known_unit(fields["unit"]):
        fields["estimated"] = True
    return Ingredient(original=phrase.strip(), **fields)


def learned_amount(before: Ingredient, after: Amount) -> LearnedAmount | None:
    """What a correction says about a vague word: a glug is 1 tbsp, not 2."""
    vague = read_amount(before.original)
    if vague is None or vague.vague_word is None or not vague.count or after.vague_word:
        return None
    return LearnedAmount(
        word=vague.vague_word, quantity=after.quantity / vague.count, unit=after.unit
    )


def keep_requested(revision: Revision, draft: RecipeDraft, request: str) -> Revision:
    """Drop any change the cook's message doesn't support.

    The local model sometimes edits lines nobody mentioned, so each change has
    to be traceable to words in the request.
    """
    asked = {singular(w) for w in _words(request)}

    def in_request(text: str) -> bool:
        return {singular(w) for w in _words(text)} <= asked

    changes = []
    for change in revision.changes:
        if change.line > len(draft.ingredients):
            continue
        current = draft.ingredients[change.line - 1]
        named = any(
            singular(w) in asked
            for w in _words(f"{current.item} {current.original}")
            if w not in _SMALL_WORDS and not w[0].isdigit()
        )
        amount = read_amount(change.new_amount or "")
        # "It was 3 lbs, not 2" names no ingredient but gives a full amount.
        gives_amount = (
            amount is not None and bool(amount.unit) and in_request(change.new_amount or "")
        )
        if not named and not (gives_amount and not change.remove):
            continue
        new_item = change.new_item if change.new_item and in_request(change.new_item) else None
        changes.append(change.model_copy(update={"new_item": new_item}))

    known = asked | {singular(w) for step in draft.steps for w in _words(step)}
    steps = revision.steps
    if steps and not {singular(w) for step in steps for w in _words(step)} <= known:
        steps = None
    has_number = any(w.isdigit() or w in NUMBER_WORDS for w in _words(request))
    return Revision(
        changes=changes,
        added_ingredients=[a for a in revision.added_ingredients if in_request(a)],
        steps=steps,
        title=revision.title if revision.title and in_request(revision.title) else None,
        servings=revision.servings if has_number else None,
        minutes=revision.minutes if has_number else None,
    )


def _title_case(title: str) -> str:
    """Capitalize a title typed all in lower case. Any other stays as it is."""
    return " ".join(w[:1].upper() + w[1:] for w in title.split()) if title.islower() else title


class RecipeInterpreter:
    def __init__(self, client: LiteLLMClient, rules: HouseholdRules) -> None:
        self._rules = rules
        self._outline = TypedPrompt(client, load_prompt("meals.outline").body, Outline, MEALS_MODEL)
        self._ingredients = TypedPrompt(
            client, load_prompt("meals.ingredients").body, ParsedIngredients, MEALS_MODEL
        )
        self._revise = TypedPrompt(client, load_prompt("meals.revise").body, Revision, MEALS_MODEL)

    async def interpret(self, text: str) -> RecipeDraft:
        """Raises NotInMessageError instead of returning ingredients nobody wrote."""
        outline = await self._quoted_outline(text)
        warnings = []
        leftovers = leftover_text(text, [outline.title, *outline.ingredients, *outline.steps])
        steps = [s.strip() for s in outline.steps if s.strip()]
        if not steps and leftovers:
            steps, leftovers = leftovers, []
        if not steps:
            warnings.append("I didn't see any cooking steps.")
        warnings += [f'I left out "{part}".' for part in leftovers]

        draft = RecipeDraft(
            title=_title_case(outline.title.strip()),
            servings=outline.servings or None,
            minutes=outline.minutes or None,
            ingredients=await self._read_ingredients(outline.title, outline.ingredients),
            steps=steps,
            source_text=text,
            warnings=warnings,
        )
        return await self._with_conflicts(draft)

    async def _quoted_outline(self, text: str) -> Outline:
        # The model sometimes rewords a line, so it gets a second try.
        for _ in range(2):
            outline = await self._outline.run(text)
            if outline.ingredients and all(is_quoted(i, text) for i in outline.ingredients):
                return outline
        raise NotInMessageError(
            "I couldn't find a full recipe in that message. Send a link, or type the ingredients."
        )

    async def from_page(self, page: PageRecipe, url: str) -> RecipeDraft:
        """A draft from a web page. Its lines are kept as the page has them."""
        draft = RecipeDraft(
            title=page.title,
            servings=page.servings,
            minutes=page.minutes,
            ingredients=await self._read_lines(page.title, page.ingredients),
            steps=page.steps,
            source_text=url,
            warnings=[] if page.steps else ["The page didn't list any cooking steps."],
        )
        return await self._with_conflicts(draft)

    async def revise(
        self, draft: RecipeDraft, request: str
    ) -> tuple[RecipeDraft, list[LearnedAmount]]:
        """Apply a correction. Also returns any vague words it redefined."""
        # A bare number answers "How many does it serve?". The model has read it
        # as an ingredient amount, so it isn't asked.
        if servings := servings_answer(draft, request):
            return draft.model_copy(update={"servings": servings}), []

        numbered = "\n".join(
            f"{n}. {i.item}: {i.quantity if i.quantity is not None else 'to taste'} {i.unit}"
            f' (written as "{i.original}")'
            for n, i in enumerate(draft.ingredients, start=1)
        )
        steps = "\n".join(f"- {s}" for s in draft.steps)
        revision = await self._revise.run(
            f"Recipe: {draft.title}\nServes: {draft.servings or 'not given'}\n"
            f"Ingredients:\n{numbered}\nSteps:\n{steps}\n\nCorrection: {request}"
        )
        revision = keep_requested(revision, draft, request)
        ingredients: list[Ingredient | None] = list(draft.ingredients)
        learned = []
        for change in revision.changes:
            current = draft.ingredients[change.line - 1]
            if change.remove:
                ingredients[change.line - 1] = None
                continue
            updates: dict[str, object] = {}
            if change.new_item:
                updates["item"] = change.new_item
            amount = read_amount(change.new_amount or "", await self._rules.vague_amounts())
            if amount is not None:
                updates |= {
                    "quantity": amount.quantity, "unit": amount.unit, "estimated": False
                }  # fmt: skip
                if lesson := learned_amount(current, amount):
                    learned.append(lesson)
            ingredients[change.line - 1] = current.model_copy(update=updates)

        added = await self._read_ingredients(draft.title, revision.added_ingredients)
        revised = draft.model_copy(
            update={
                "title": revision.title or draft.title,
                "servings": revision.servings or draft.servings,
                "minutes": revision.minutes or draft.minutes,
                "steps": revision.steps or draft.steps,
                "ingredients": [i for i in ingredients if i is not None] + added,
                "warnings": [],
            }
        )
        return await self._with_conflicts(revised), learned

    async def _with_conflicts(self, draft: RecipeDraft) -> RecipeDraft:
        conflicts = find_conflicts(draft.ingredients, await self._rules.preferences())
        return draft.model_copy(update={"warnings": [*conflicts, *draft.warnings]})

    async def _read_ingredients(self, title: str, phrases: list[str]) -> list[Ingredient]:
        return await self._read_lines(title, [p for x in phrases for p in split_phrase(x)])

    async def _read_lines(self, title: str, phrases: list[str]) -> list[Ingredient]:
        vague = await self._rules.vague_amounts()
        batches = [phrases[i : i + _BATCH_SIZE] for i in range(0, len(phrases), _BATCH_SIZE)]
        results = await asyncio.gather(*(self._read_batch(title, b) for b in batches))
        return [
            to_ingredient(phrase, parsed, vague)
            for batch, parsed_batch in zip(batches, results, strict=True)
            for phrase, parsed in zip(batch, parsed_batch, strict=True)
        ]

    async def _read_batch(self, title: str, phrases: list[str]) -> list[ParsedIngredient]:
        numbered = "\n".join(f"{n}. {p}" for n, p in enumerate(phrases, start=1))
        result = await self._ingredients.run(f"Dish: {title}\n\n{numbered}")
        if len(result.ingredients) == len(phrases):
            return result.ingredients
        # The model merged or split a line, so positions can't be trusted.
        singles = await asyncio.gather(
            *(self._ingredients.run(f"Dish: {title}\n\n1. {p}") for p in phrases)
        )
        return [
            single.ingredients[0] if single.ingredients else ParsedIngredient(item=phrase)
            for single, phrase in zip(singles, phrases, strict=True)
        ]
