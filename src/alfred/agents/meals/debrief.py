"""The end of a turn: what was asked, what the log shows, and whether the reply matches.

Pure functions. The model writes the overview, and this decides if it can be used.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from enum import StrEnum

from pydantic import Field

from alfred.agents.meals.outcomes import SkillName
from scaffold.routing.typed_models import ModelReply
from scaffold.tools.action_log import NOT_DONE, Action, ActionStatus


class Request(ModelReply):
    request: str
    skill: SkillName | None  # None for something no skill covers
    needs_change: bool


class Requests(ModelReply):
    requests: list[Request]


class RequestStatus(StrEnum):
    DONE = "done"
    WAITING = "waiting"
    NOT_DONE = "not_done"
    ANSWERED = "answered"


class RequestResult(ModelReply):
    request: int = Field(ge=1)
    status: RequestStatus
    actions: list[int] = []


class Debrief(ModelReply):
    results: list[RequestResult]
    reply: str


# A reply may only claim a change if one of these tools did it this turn.
_CLAIMS: tuple[tuple[re.Pattern[str], frozenset[str]], ...] = (
    (re.compile(r"\bdeleted\b", re.I), frozenset()),  # code announces confirmed deletes
    (re.compile(r"\bsaved\b(?! (?:recipes?|one)\b)", re.I), frozenset({"save_draft"})),
    (
        re.compile(r"\badded\b", re.I),
        frozenset({"add_items", "add_recipe_to_list", "change_draft", "change_saved_recipe"}),
    ),
    (
        re.compile(r"\b(?:removed|took out|taken out|left out)\b", re.I),
        frozenset({"remove_items", "change_draft", "change_saved_recipe", "check_items",
                   "remove_preference", "discard_draft"}),
    ),
    (
        re.compile(r"\b(?:updated|changed|renamed|now serves)\b", re.I),
        frozenset({"change_draft", "change_saved_recipe", "set_serving_rule", "set_preference",
                   "remove_preference", "set_favorite", "add_items", "add_recipe_to_list",
                   "check_items", "remove_items"}),
    ),
    (
        re.compile(r"\b(?:checked off|marked)\b", re.I),
        frozenset({"check_items", "set_favorite"}),
    ),
)  # fmt: skip
# "It isn't saved yet" and "once it's saved" claim nothing.
_NOT_A_CLAIM_RE = re.compile(
    r"(?:\b(?:not|once|after|before|until|if|when|to be|be|want|would|like|your|yet|have any|no)\b"
    r"|n[’']t\b)[^.!?;]*$",
    re.I,
)
_ADMITS_RE = re.compile(r"\b(?:not|no|nothing|unable|failed|couldn|only)\b|n[’']t\b", re.I)


def false_claim(text: str, done: set[str]) -> str | None:
    """The first word in a reply that claims a change no tool made."""
    for sentence in re.split(r"(?<=[.!?])\s+|\n+", text):
        if sentence.rstrip().endswith("?"):
            continue
        for pattern, tools in _CLAIMS:
            for match in pattern.finditer(sentence):
                if not tools & done and not _NOT_A_CLAIM_RE.search(sentence[: match.start()]):
                    return match[0]
    return None


def admits(text: str) -> bool:
    """The reply says something didn't or can't happen."""
    return bool(_ADMITS_RE.search(text))


def numbered(lines: Sequence[str]) -> str:
    return "\n".join(f"{n}. {line}" for n, line in enumerate(lines, start=1))


def debrief_input(requests: Sequence[str], actions: Sequence[Action], draft_reply: str) -> str:
    log = "\n".join(f"{a.number}. {a.tool}, {a.status.value}: {a.summary}" for a in actions)
    return (
        f"The user asked for:\n{numbered(requests)}\n\nLog:\n{log or 'No tools were used.'}\n\n"
        f"Draft reply: {draft_reply or '(none)'}"
    )


def problem_with(
    debrief: Debrief, requests: Sequence[str], actions: Sequence[Action], can_wait: bool
) -> str | None:
    """Why the overview doesn't match the log, or None if it does."""
    by_number = {a.number: a for a in actions}
    if sorted(r.request for r in debrief.results) != list(range(1, len(requests) + 1)):
        return "Give one result for every request."
    cited: set[int] = set()
    for result in debrief.results:
        cited |= set(result.actions)
        statuses = {by_number[n].status for n in result.actions if n in by_number}
        if result.status is RequestStatus.DONE and ActionStatus.DONE not in statuses:
            return f"Nothing in the log shows request {result.request} was done."
        if result.status is RequestStatus.WAITING and not can_wait:
            return f"Nothing is waiting for the user, so request {result.request} isn't waiting."
    for action in actions:
        if action.worth_telling and action.status in NOT_DONE and action.number not in cited:
            return f"Action {action.number} didn't work, and no result mentions it."
    if not debrief.reply.strip():
        return "The reply is empty."
    done = {a.tool for a in actions if a.status is ActionStatus.DONE}
    if claim := false_claim(debrief.reply, done):
        return f'The reply says "{claim}", but nothing in the log did that.'
    unfinished = any(r.status is RequestStatus.NOT_DONE for r in debrief.results)
    if unfinished and not admits(debrief.reply):
        return "The reply has to say what didn't get done."
    return None


def skipped(debrief: Debrief, requests: Sequence[str]) -> list[str]:
    """Requests no tool even tried."""
    return [
        requests[r.request - 1]
        for r in debrief.results
        if r.status is RequestStatus.NOT_DONE and not r.actions
    ]


def unfinished(debrief: Debrief) -> set[int]:
    """Numbers of the requests that aren't settled."""
    settled = (RequestStatus.DONE, RequestStatus.ANSWERED)
    return {r.request for r in debrief.results if r.status not in settled}


def from_log(requests: Sequence[str], actions: Sequence[Action], stopped: bool) -> str:
    """The overview written by code, for when the model's can't be used."""
    told = [a for a in actions if a.worth_telling]
    groups = {
        "Done:": [a.summary for a in told if a.status is ActionStatus.DONE],
        "Waiting for your yes:": [a.summary for a in told if a.status is ActionStatus.WAITING],
        "Not done:": [
            a.summary or f"{a.tool.replace('_', ' ')} didn't finish"
            for a in told
            if a.status in NOT_DONE
        ],
    }
    parts = [
        f"{title}\n" + "\n".join(f"• {line}" for line in lines)
        for title, lines in groups.items()
        if lines
    ]
    if stopped:
        parts.insert(0, "I ran into a problem and stopped partway.")
        if not told:
            parts.append("Nothing was changed. Could you try it again?")
    if len(requests) > 1:
        parts.append("You asked for:\n" + "\n".join(f"• {r}" for r in requests))
    return "\n\n".join(parts).replace("the user's yes", "your yes")
