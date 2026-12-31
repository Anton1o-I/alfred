"""Prompt assembly for the completion-cheer specialist.

The LLM produces a single one-line celebration when a chore is marked
complete via email. The voice is Alfred — same dry British-butler-coded
tone as the shame specialist, but with positive valence: instead of
roasting the situation, it celebrates the resolved state.

Layering mirrors the shame specialist:
- This module owns the *prompts*.
- The specialist (`specialist.py`) owns the *call*.
- The renderer (`agents/tasks/replies.py`) consumes the resulting string
  and substitutes it for the static "Chore completed" banner.
"""

from __future__ import annotations

import json
import random
from typing import TYPE_CHECKING

from alfred.prompts import load_prompt

if TYPE_CHECKING:
    from alfred.specialists.celebrate.specialist import CompletionCheerInput


# Number of few-shot examples to include per call. The pool is larger
# than this so each invocation sees a different anchor set, which keeps
# the model from copying specific phrases.
_FEW_SHOT_SAMPLE_SIZE: int = 8


# Worked examples across diverse chore categories. These anchor the
# model's voice — keep them excellent. Each example shows
# (chore title + assignee) → a cheer that's specific to that situation.
CHEER_FEW_SHOT: list[dict[str, object]] = [
    {
        "title": "Walk the dog",
        "assignee": "primary",
        "cheer": "Nicely done — the dog has filed an enthusiastic five-star review.",
    },
    {
        "title": "Feed the cat",
        "assignee": "secondary",
        "cheer": "Well done. The cat has, briefly, no formal grievances.",
    },
    {
        "title": "Clean bathroom",
        "assignee": "primary",
        "cheer": "Splendid — the grout is no longer keeping a diary.",
    },
    {
        "title": "Take out trash",
        "assignee": "household",
        "cheer": "Bravo. The kitchen has exhaled.",
    },
    {
        "title": "Water plants",
        "assignee": "secondary",
        "cheer": "Well done — the basil has retracted its resignation letter.",
    },
    {
        "title": "Pay credit card bill",
        "assignee": "primary",
        "cheer": "Excellent. Future-you sends thanks across the wire.",
    },
    {
        "title": "Pay water bill",
        "assignee": "primary",
        "cheer": "Capital — the utility company has nothing to write home about.",
    },
    {
        "title": "Mow lawn",
        "assignee": "household",
        "cheer": "Top marks. The lawn has been returned to its civic duties.",
    },
    {
        "title": "Change air filter",
        "assignee": "primary",
        "cheer": "Quite right — the HVAC is breathing through cotton, not wool.",
    },
    {
        "title": "Grocery shopping",
        "assignee": "secondary",
        "cheer": "Splendid. The fridge has resumed its responsibilities.",
    },
    {
        "title": "Wash car",
        "assignee": "primary",
        "cheer": "Bravo — the finger-graffiti has been escorted off the premises.",
    },
    {
        "title": "Clean fridge",
        "assignee": "household",
        "cheer": "Well done — the archaeology dig has been respectfully closed.",
    },
    {
        "title": "Schedule dentist appointment",
        "assignee": "secondary",
        "cheer": "Excellent — the molars have withdrawn their formal complaint.",
    },
    {
        "title": "Replace smoke detector batteries",
        "assignee": "primary",
        "cheer": "Nicely done. The chirp has been escorted out of the soundtrack.",
    },
    {
        "title": "Wash dishes",
        "assignee": "secondary",
        "cheer": "Capital — the sink's thermocline has been peacefully dispersed.",
    },
    {
        "title": "Fold the laundry",
        "assignee": "primary",
        "cheer": "Bravo — the fabric mountain has been demoted to a tidy plateau.",
    },
    {
        "title": "Vacuum the living room",
        "assignee": "secondary",
        "cheer": "Well done. The rug is once again a rug, and not a meadow.",
    },
    {
        "title": "Return library books",
        "assignee": "household",
        "cheer": "Splendid — the librarian's dreams have settled into pleasant indifference.",
    },
    {
        "title": "Clean the gutters",
        "assignee": "primary",
        "cheer": "Top marks. The wetland habitat has been respectfully relocated.",
    },
    {
        "title": "Oil change",
        "assignee": "primary",
        "cheer": "Quite right — the engine has stopped composing its maraca solo.",
    },
    {
        "title": "Buy birthday card for mom",
        "assignee": "primary",
        "cheer": "Excellent — the pharmacy aisle releases you from its vigil.",
    },
    {
        "title": "Sweep the porch",
        "assignee": "household",
        "cheer": "Nicely done. The welcome mat is welcoming again, not accumulating.",
    },
    {
        "title": "Submit expense report",
        "assignee": "primary",
        "cheer": "Bravo — accounting has cautiously updated your tense to present.",
    },
    {
        "title": "RSVP to wedding",
        "assignee": "secondary",
        "cheer": "Well done — the seating chart has gratefully unlocked your row.",
    },
]


def _format_few_shot_line(ex: dict[str, object]) -> str:
    return (
        f"- title={ex['title']!r} assignee={ex['assignee']!r} "
        f"→ {ex['cheer']!r}"
    )


def build_cheer_prompt(item: CompletionCheerInput) -> str:
    """Assemble few-shot + the single completed chore + JSON instruction.

    The returned string is a single user-message body suitable for a
    chat-completion call where `CHEER_SYSTEM` is sent separately as the
    system message.
    """
    sample_size = min(_FEW_SHOT_SAMPLE_SIZE, len(CHEER_FEW_SHOT))
    sampled = random.sample(CHEER_FEW_SHOT, k=sample_size)
    few_shot_block = "\n".join(_format_few_shot_line(ex) for ex in sampled)
    request_item = {
        "chore_id": item.chore_id,
        "title": item.title,
        "assignee": item.assignee,
    }
    return load_prompt("celebrate.request").fill(
        examples=few_shot_block, chore=json.dumps(request_item, indent=2)
    )
