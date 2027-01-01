"""Decides whether a message is a yes. Code does this, so the model can't approve for the user."""

from __future__ import annotations

import re

from alfred.agents.meals.page_recipe import links_in

_MAX_APPROVAL_WORDS = 20
_MAX_CONFIRM_WORDS = 7
_APPROVES_RE = re.compile(
    r"^\W*(?:yes|yep|yeah|yup|sure|ok|okay|go ahead|do it|please|save|keep|add it|confirm(?:ed)?"
    r"|(?:that |it |this )?(?:looks?|sounds?) (?:good|great|right|perfect)|perfect|great|good"
    r"|(?:that|this) works|love it)\b",
    re.I,
)
_HEDGES_RE = re.compile(
    r"\b(?:no|not|never|but|except|instead|wait|nope|cancel|hold on|\w+n[’']t)\b|\?", re.I
)
_CONFIRMS_RE = re.compile(r"^\W*(?:yes|yep|yeah|yup|confirm(?:ed)?|go ahead|do it)\b", re.I)
# These are only a yes when nothing follows. "OK, what about the milk" isn't one.
_CONFIRMS_ALONE_RE = re.compile(
    r"^\W*(?:ok|okay|sure|please do|(?:delete|remove) (?:it|that))(?:,? (?:please|thanks))?\W*$",
    re.I,
)


def _is_clear(text: str, max_words: int) -> bool:
    return len(text.split()) <= max_words and not _HEDGES_RE.search(text) and not links_in(text)


def approves_draft(text: str) -> bool:
    """Agrees to save the recipe on screen. It may ask for more, like the shopping list."""
    return bool(_APPROVES_RE.match(text)) and _is_clear(text, _MAX_APPROVAL_WORDS)


def confirms_delete(text: str) -> bool:
    """Stricter than approving a draft, because it removes something."""
    agrees = _CONFIRMS_RE.match(text) or _CONFIRMS_ALONE_RE.match(text)
    return bool(agrees) and _is_clear(text, _MAX_CONFIRM_WORDS)
