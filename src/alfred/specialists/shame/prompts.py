"""Prompt assembly for the shame-roast specialist.

The LLM produces one roast line per overdue chore so the daily briefing
can replace the static "{days}d overdue" fallback with a contextual
ribbing. Voice is "Alfred, the household's mildly disappointed assistant" —
dry, observational, never cruel.

Layering:
- This module owns the *prompts*. YAML owns the *structure* (tier number,
  ranges, row prefix, fallback label).
- The specialist (`shame_specialist.py`) owns the *call*. It imports
  `build_roast_prompt` from here.
- Every other LLM specialist in the repo keeps its prompts in a sibling
  `prompts.py` / inline constants; this file follows that convention.
"""

from __future__ import annotations

import json
import random
from typing import TYPE_CHECKING

from alfred.prompts import load_prompt

if TYPE_CHECKING:
    from alfred.specialists.shame.specialist import ChoreRoastInput


# Number of few-shot examples to include per call. The pool is larger
# than this so each invocation sees a different anchor set, which
# reduces the model's tendency to copy specific phrases day-to-day.
_FEW_SHOT_SAMPLE_SIZE: int = 12


# Worked examples across diverse chore categories and all three tiers.
# These anchor the model's voice — keep them excellent. Each example shows
# (chore title + tier + days) → a roast that's specific to that situation.
ROAST_FEW_SHOT: list[dict[str, object]] = [
    {
        "title": "Clean bathroom",
        "assignee": "primary",
        "tier": 1,
        "days": 4,
        "roast": "The grout is starting to take notes.",
    },
    {
        "title": "Walk the dog",
        "assignee": "secondary",
        "tier": 1,
        "days": 3,
        "roast": "The dog has prepared a brief, mostly disappointed sigh.",
    },
    {
        "title": "Take out trash",
        "assignee": "primary",
        "tier": 2,
        "days": 8,
        "roast": "The kitchen has begun composing its own smell.",
    },
    {
        "title": "Water plants",
        "assignee": "secondary",
        "tier": 2,
        "days": 9,
        "roast": "The fern is rehearsing its resignation speech.",
    },
    {
        "title": "Pay credit card bill",
        "assignee": "primary",
        "tier": 3,
        "days": 16,
        "roast": "The APR has acquired its own zip code.",
    },
    {
        "title": "Mow lawn",
        "assignee": "household",
        "tier": 3,
        "days": 21,
        "roast": "Cartographers may shortly need to revise the property lines.",
    },
    {
        "title": "Change air filter",
        "assignee": "primary",
        "tier": 2,
        "days": 11,
        "roast": "The HVAC is breathing through what is, charitably, a sweater.",
    },
    {
        "title": "Grocery shopping",
        "assignee": "secondary",
        "tier": 1,
        "days": 3,
        "roast": "The fridge contains: condiments and a single, hopeful onion.",
    },
    {
        "title": "Wash car",
        "assignee": "primary",
        "tier": 2,
        "days": 10,
        "roast": "Someone has finger-drawn 'wash me' in three languages.",
    },
    {
        "title": "Clean fridge",
        "assignee": "household",
        "tier": 3,
        "days": 28,
        "roast": "Archaeologists have begun carbon-dating the leftover containers.",
    },
    {
        "title": "Schedule dentist appointment",
        "assignee": "secondary",
        "tier": 2,
        "days": 12,
        "roast": "The molars are filing a formal complaint with management.",
    },
    {
        "title": "Replace smoke detector batteries",
        "assignee": "primary",
        "tier": 1,
        "days": 4,
        "roast": "The chirp is now part of the soundtrack of your home.",
    },
    {
        "title": "Wash dishes",
        "assignee": "secondary",
        "tier": 2,
        "days": 7,
        "roast": "The sink has begun developing its own thermocline.",
    },
    {
        "title": "Fold the laundry",
        "assignee": "primary",
        "tier": 1,
        "days": 3,
        "roast": "The clean clothes have constructed a small fabric mountain.",
    },
    {
        "title": "Pay water bill",
        "assignee": "primary",
        "tier": 2,
        "days": 9,
        "roast": "The utility company has begun composing a haiku about you.",
    },
    {
        "title": "Vacuum the living room",
        "assignee": "secondary",
        "tier": 1,
        "days": 5,
        "roast": "The rug is auditioning for the role of 'meadow'.",
    },
    {
        "title": "Replace lightbulb in hallway",
        "assignee": "primary",
        "tier": 2,
        "days": 8,
        "roast": "Bumping into walls has become a known household ritual.",
    },
    {
        "title": "Return library books",
        "assignee": "household",
        "tier": 3,
        "days": 19,
        "roast": "The librarian dreams of you, and not kindly.",
    },
    {
        "title": "Clean the gutters",
        "assignee": "primary",
        "tier": 3,
        "days": 24,
        "roast": "The gutters are now a thriving wetland habitat.",
    },
    {
        "title": "RSVP to wedding",
        "assignee": "secondary",
        "tier": 2,
        "days": 6,
        "roast": "The couple has begun mentally seating you near the kitchen.",
    },
    {
        "title": "Oil change",
        "assignee": "primary",
        "tier": 2,
        "days": 10,
        "roast": "The engine is doing its best impression of a maraca.",
    },
    {
        "title": "Buy birthday card for mom",
        "assignee": "primary",
        "tier": 1,
        "days": 2,
        "roast": "The pharmacy aisle is, against all odds, still waiting.",
    },
    {
        "title": "Sweep the porch",
        "assignee": "household",
        "tier": 1,
        "days": 4,
        "roast": "The welcome mat is at this point a leaf collection.",
    },
    {
        "title": "Restock toilet paper",
        "assignee": "household",
        "tier": 2,
        "days": 7,
        "roast": "The household is one inconvenient sneeze from chaos.",
    },
    {
        "title": "Submit expense report",
        "assignee": "primary",
        "tier": 3,
        "days": 22,
        "roast": "Accounting has begun referring to you in the past tense.",
    },
]


def _format_few_shot_line(ex: dict[str, object]) -> str:
    return (
        f"- title={ex['title']!r} assignee={ex['assignee']!r} "
        f"tier={ex['tier']} days={ex['days']} → {ex['roast']!r}"
    )


def build_roast_prompt(items: list[ChoreRoastInput]) -> str:
    """Assemble system + few-shot + JSON-structured request.

    The returned string is a single user-message body suitable for a
    chat-completion call where `ROAST_SYSTEM` is sent separately as the
    system message.
    """
    sample_size = min(_FEW_SHOT_SAMPLE_SIZE, len(ROAST_FEW_SHOT))
    sampled = random.sample(ROAST_FEW_SHOT, k=sample_size)
    few_shot_block = "\n".join(_format_few_shot_line(ex) for ex in sampled)
    request_items = [
        {
            "chore_id": it.chore_id,
            "title": it.title,
            "assignee": it.assignee,
            "tier": it.tier,
            "days": it.days,
        }
        for it in items
    ]
    return load_prompt("shame.request").fill(
        examples=few_shot_block, chores=json.dumps(request_items, indent=2)
    )
