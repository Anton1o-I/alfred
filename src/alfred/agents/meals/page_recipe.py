"""Reads the recipe a web page publishes as structured data. No model involved."""

from __future__ import annotations

import re
from collections.abc import Callable

from pydantic import BaseModel
from recipe_scrapers import scrape_html

from scaffold.integrations.web_page import PageError, fetch_page

LINK_RE = re.compile(r"https?://[^\s<>\"')\]]+", re.I)
_TRAILING = ".,;:!?"
# Checkbox and bullet characters some recipe plugins put before each line.
_MARKS_RE = re.compile(r"^[\s▢☐□•◦▪\-*]+")
_NO_RECIPE = "I opened the page but found no recipe on it. You can paste the recipe here instead."


class PageRecipe(BaseModel):
    title: str
    servings: int | None
    minutes: int | None
    ingredients: list[str]
    steps: list[str]


def links_in(text: str) -> list[str]:
    return [link.rstrip(_TRAILING) for link in LINK_RE.findall(text)]


def _clean(text: str) -> str:
    return " ".join(_MARKS_RE.sub("", text).split())


def _or[T](read: Callable[[], T], default: T) -> T:
    """A field the page leaves out raises, with a type that depends on the site."""
    try:
        return read() or default
    except Exception:  # noqa: BLE001
        return default


def parse_recipe(html: str, url: str) -> PageRecipe:
    try:
        page = scrape_html(html, org_url=url, supported_only=False)
    except Exception:  # noqa: BLE001 — the library raises many types on odd pages
        raise PageError(_NO_RECIPE) from None
    ingredients = [c for i in _or(page.ingredients, []) if (c := _clean(i))]
    title = _clean(_or(page.title, ""))
    if not ingredients or not title:
        raise PageError(_NO_RECIPE)
    servings = re.search(r"\d+", str(_or(page.yields, "")))
    minutes = _or(page.total_time, None)
    return PageRecipe(
        title=title,
        servings=int(servings[0]) or None if servings else None,
        minutes=int(minutes) if minutes else None,
        ingredients=ingredients,
        steps=[c for s in _or(page.instructions_list, []) if (c := " ".join(s.split()))],
    )


async def read_recipe_page(url: str) -> PageRecipe:
    return parse_recipe(await fetch_page(url), url)
