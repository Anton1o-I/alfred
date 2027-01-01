"""What the meals agent keeps during a turn, and between turns of a conversation."""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, field

from alfred.agents.meals.debrief import Request
from alfred.agents.meals.outcomes import SkillName
from alfred.agents.meals.schemas import RecipeDraft, RecipeSummary
from scaffold.tools.action_log import ActionLog

_MAX_CONVERSATIONS = 200


@dataclass
class Conversation:
    """Held in memory. A restart forgets it, and Alfred asks again."""

    id: str
    links: set[str] = field(default_factory=set)  # every link the user has sent
    pending_delete: RecipeSummary | None = None
    waiting: list[Request] = field(default_factory=list)  # for when the draft is approved


@dataclass
class Turn:
    conversation: Conversation
    latest: str
    actions: ActionLog
    draft_before: RecipeDraft | None  # the draft the user had already seen
    draft_after: RecipeDraft | None = None  # set when this turn changed it
    skills: set[SkillName] = field(default_factory=set)
    requests: list[Request] = field(default_factory=list)
    was_nudged: bool = False
    shown: dict[str, str] = field(default_factory=dict)  # put on screen word for word, by code
    lessons: list[str] = field(default_factory=list)

    @property
    def request_texts(self) -> list[str]:
        return [r.request for r in self.requests]

    @property
    def draft(self) -> RecipeDraft | None:
        return self.draft_after or self.draft_before


class Conversations:
    def __init__(self) -> None:
        self._by_id: OrderedDict[str, Conversation] = OrderedDict()

    def get(self, conversation_id: str) -> Conversation:
        conversation = self._by_id.setdefault(conversation_id, Conversation(conversation_id))
        self._by_id.move_to_end(conversation_id)
        while len(self._by_id) > _MAX_CONVERSATIONS:
            self._by_id.popitem(last=False)
        return conversation
