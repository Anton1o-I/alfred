"""One turn of the meals agent.

read_requests ─┬─ work ── debrief ─┬─ END
               │    └──────────────┘ once more, if a request was skipped
               └─ END (a confirmed delete)

`work` is a Pydantic AI agent that picks its own skills and tools. The steps
around it hold it to what was asked and to what the action log shows.
"""

from __future__ import annotations

from collections.abc import Callable, Collection
from typing import TYPE_CHECKING, TypedDict

import structlog
from langgraph.graph import END, StateGraph
from pydantic_ai import Agent, ModelRetry, RunContext
from pydantic_ai.messages import ModelMessage
from pydantic_ai.usage import RunUsage, UsageLimits

from alfred.agents.meals import debrief as checks
from alfred.agents.meals.approval import approves_draft, confirms_delete
from alfred.agents.meals.interpret import MEALS_MODEL, servings_answer
from alfred.agents.meals.outcomes import SkillName
from alfred.agents.meals.page_recipe import links_in
from alfred.agents.meals.recipes import RecipeBook
from alfred.agents.meals.schemas import RecipeSummary
from alfred.agents.meals.toolbox import SKILLS, MealsTools
from alfred.agents.meals.turn import Turn
from alfred.prompts import load_prompt
from scaffold.routing.typed_models import TypedPrompt, chat_model
from scaffold.tools.action_log import NOT_DONE, ActionKind, ActionStatus

if TYPE_CHECKING:
    from langgraph.graph.state import CompiledStateGraph

    from scaffold.routing.clients import LiteLLMClient

log = structlog.get_logger()

_MAX_MODEL_CALLS = 15
_MAX_TRIES = 2  # at a request the first try skipped, and at an overview that fails its check
_REQUEST_CHARS = 1_500  # enough to see that a pasted recipe is one
# "yes" and "looks good" ask for nothing new. Longer approvals may.
_SHORT_APPROVAL_WORDS = 5
_MAX_TITLES = 60


class TurnState(TypedDict, total=False):
    turn: Turn
    message: str  # may include earlier turns
    usage: RunUsage
    reply: str
    tries: int
    left_over: list[str]  # requests to go back for
    history: list[ModelMessage]  # the first try, so the second knows what is done
    stopped: bool  # the agent crashed or ran out of model calls
    finished: bool


def _instructions(ctx: RunContext[Turn]) -> str:
    turn = ctx.deps
    parts = [
        f"The {name} skill is loaded:\n{SKILLS[name].instructions}" for name in sorted(turn.skills)
    ]
    if turn.draft is not None:
        parts.append(f'The draft "{turn.draft.title}" is on the user\'s screen and not saved.')
    if len(turn.requests) > 1:
        parts.append(f"The newest message asks for:\n{checks.numbered(turn.request_texts)}")
    return "\n\n".join(parts)


def _untouched(turn: Turn, tools: MealsTools) -> list[checks.Request]:
    """Requests that need a change no tool has tried to make."""
    drafting = [r for r in turn.requests if r.needs_change and r.skill is SkillName.SAVE_RECIPE]
    used = {a.tool for a in turn.actions.actions}
    if len(drafting) > 1 and "import_recipe" in used and "change_draft" not in used:
        # "Save this link but skip the nuts": opening the link isn't the whole job, and a
        # change to a draft never has to wait for a yes.
        return drafting[1:]
    return [
        r
        for r in turn.requests
        if r.needs_change
        and r.skill is not None
        and not tools.tried(turn, r.skill)
        # With a draft on screen, the rest may have to wait for a yes.
        and (turn.draft is None or r.skill is SkillName.SAVE_RECIPE)
    ]


def _reply_checker(tools: MealsTools) -> Callable[[RunContext[Turn], str], str]:
    """Sends a reply back when it doesn't fit what the tools did."""

    def check(ctx: RunContext[Turn], text: str) -> str:
        turn = ctx.deps
        if not text.strip():
            raise ModelRetry("Your reply was empty. Use a tool, or answer the user.")
        opened = any(a.tool == "import_recipe" for a in turn.actions.actions)
        if links_in(turn.latest) and not opened:
            turn.skills.add(SkillName.SAVE_RECIPE)
            raise ModelRetry("The user sent a link and you haven't opened it. Call import_recipe.")
        untouched = _untouched(turn, tools)
        # Asked once. After that the model may have a good reason, like a missing link,
        # and the debrief checks what it says.
        if untouched and not turn.was_nudged:
            turn.was_nudged = True
            turn.skills.update(r.skill for r in untouched if r.skill is not None)
            raise ModelRetry(
                f"You haven't used a tool for this yet: {'; '.join(r.request for r in untouched)}. "
                "Use its tool now. If you have no tool for part of it, do the rest, then say so."
            )
        used_tools = any(a.tool != "load_skill" for a in turn.actions.actions)
        if checks.admits(text) and not used_tools and turn.skills != set(SkillName):
            turn.skills = set(SkillName)
            raise ModelRetry(
                "You have more tools now, because every skill is loaded. Use one if it helps. If "
                "none does, give the same answer."
            )
        if claim := checks.false_claim(text, turn.actions.done()):
            raise ModelRetry(
                f'You said "{claim}", but no tool did that. Use the tool, or correct your reply.'
            )
        return text

    return check


def build_agent(
    client: LiteLLMClient, tools: MealsTools, allowed: Collection[str]
) -> Agent[Turn, str]:
    skills = "\n".join(f"- {name}: {skill.summary}" for name, skill in SKILLS.items())
    agent = Agent(
        chat_model(client, MEALS_MODEL),
        deps_type=Turn,
        toolsets=[tools.toolset(allowed)],
        instructions=load_prompt("meals.agent").fill(skills=skills),
        output_retries=2,
    )
    agent.instructions(_instructions)
    agent.output_validator(_reply_checker(tools))
    return agent


class _Steps:
    """The three steps of a turn, as graph nodes."""

    def __init__(
        self, client: LiteLLMClient, tools: MealsTools, allowed: Collection[str], book: RecipeBook
    ) -> None:
        self._tools, self._book = tools, book
        self._agent = build_agent(client, tools, allowed)
        self._requests = TypedPrompt(
            client, load_prompt("meals.requests").text, checks.Requests, MEALS_MODEL
        )
        self._debrief = TypedPrompt(
            client, load_prompt("meals.debrief").text, checks.Debrief, MEALS_MODEL
        )

    async def read_requests(self, state: TurnState) -> TurnState:
        turn = state["turn"]
        conversation, latest = turn.conversation, turn.latest
        pending, conversation.pending_delete = conversation.pending_delete, None
        if pending is not None and confirms_delete(latest):
            # The user's yes is to this one recipe, so no model gets a say in it.
            return {"reply": await self._delete(turn, pending), "finished": True}

        found = await self._list_requests(turn, state["usage"])
        turn.requests = list({r.request: r for r in found}.values())
        # Nothing listed can also mean the step missed it, so the agent gets every skill.
        turn.skills = {r.skill for r in turn.requests if r.skill} or set(SkillName)
        if turn.draft is not None or links_in(latest):
            turn.skills.add(SkillName.SAVE_RECIPE)
        await turn.actions.note("read_requests", [r.model_dump(mode="json") for r in found])
        return {}

    async def _delete(self, turn: Turn, recipe: RecipeSummary) -> str:
        action = await turn.actions.start(
            "delete_recipe", ActionKind.CHANGE, {"recipe_id": recipe.id}
        )
        await self._book.delete(recipe.id)
        summary = f"Deleted {recipe.title}."
        await turn.actions.finish(action, ActionStatus.DONE, summary)
        return summary

    async def _list_requests(self, turn: Turn, usage: RunUsage) -> list[checks.Request]:
        """What the newest message asks for, plus what was waiting for its yes."""
        conversation, latest = turn.conversation, turn.latest
        draft = turn.draft
        approved = draft is not None and approves_draft(latest)
        found: list[checks.Request] = []
        if approved and draft is not None:
            save = checks.Request(
                request=f"save {draft.title}", skill=SkillName.SAVE_RECIPE, needs_change=True
            )
            found = [save, *conversation.waiting]
        if draft is not None and (servings := servings_answer(draft, latest)):
            found = [
                checks.Request(
                    request=f"the draft serves {servings}",
                    skill=SkillName.SAVE_RECIPE,
                    needs_change=True,
                )
            ]
        elif not (approved and len(latest.split()) <= _SHORT_APPROVAL_WORDS):
            titles = [r.title for r in await self._book.find()][:_MAX_TITLES]
            listed = await self._requests.run(
                f"Saved recipes: {'; '.join(titles) or 'none'}\n"
                f"Draft on screen, not saved: {draft.title if draft else 'none'}\n\n"
                f"Message: {latest[:_REQUEST_CHARS]}",
                usage=usage,
            )
            # On a yes, "save it" is already on the list.
            found += [
                r
                for r in listed.requests
                if r.request.strip() and not (approved and r.skill is SkillName.SAVE_RECIPE)
            ]
        return found

    async def work(self, state: TurnState) -> TurnState:
        turn, prompt = state["turn"], state["message"]
        if left_over := state.get("left_over"):
            prompt = (
                "This part isn't done yet. Everything else is finished, so do only this now:\n"
                f"{checks.numbered(left_over)}"
            )
        tries = state.get("tries", 0) + 1
        limit = UsageLimits(request_limit=state["usage"].requests + _MAX_MODEL_CALLS)
        try:
            run = await self._agent.run(
                prompt,
                deps=turn,
                usage=state["usage"],
                usage_limits=limit,
                message_history=state.get("history"),
            )
        except Exception as e:  # noqa: BLE001 — debrief reports what finished before this
            # Type only: the text can quote the user's message. The full one is in the database.
            log.error("meals_agent_stopped", error_type=type(e).__name__)
            await turn.actions.note("stopped", str(e))
            return {"tries": tries, "left_over": [], "stopped": True, "reply": ""}
        return {
            "tries": tries, "left_over": [], "reply": run.output, "history": run.all_messages()
        }  # fmt: skip

    def _keep_waiting(self, turn: Turn, open_ones: set[int] | None = None) -> None:
        """Remember what can go ahead once the draft on screen is approved."""
        if turn.draft is None:
            turn.conversation.waiting = []
            return
        if open_ones is None:  # no overview to go by, so only what clearly can't happen yet
            later = [
                r
                for r in turn.requests
                if r.skill is SkillName.SHOPPING_LIST and not self._tools.tried(turn, r.skill)
            ]
        else:
            later = [
                r
                for n, r in enumerate(turn.requests, start=1)
                if n in open_ones and r.skill not in (None, SkillName.SAVE_RECIPE)
            ]
        later = [r for r in later if r.needs_change]
        # A turn that only corrects the draft mustn't forget what it was for.
        known = {r.request: r for r in [*turn.conversation.waiting, *later]}
        turn.conversation.waiting = list(known.values())

    async def debrief(self, state: TurnState) -> TurnState:
        turn, reply = state["turn"], state["reply"]
        actions, requests = turn.actions.actions, turn.request_texts
        if state.get("stopped"):
            self._keep_waiting(turn)
            return {"reply": checks.from_log(requests, actions, stopped=True)}
        trouble = any(a.worth_telling and a.status in NOT_DONE for a in actions)
        if len(requests) <= 1 and not trouble and not _untouched(turn, self._tools):
            self._keep_waiting(turn)
            return {}
        requests = requests or [turn.latest[:_REQUEST_CHARS]]
        can_wait = turn.draft is not None or turn.conversation.pending_delete is not None
        text = checks.debrief_input(requests, actions, reply)
        problem: str | None = None
        for _ in range(_MAX_TRIES):
            fix = f"\n\nYour last answer was wrong: {problem}" if problem else ""
            try:
                overview = await self._debrief.run(text + fix, usage=state["usage"])
            except Exception as e:  # noqa: BLE001 — code can write it instead
                log.error("meals_debrief_failed", error_type=type(e).__name__)
                break
            problem = checks.problem_with(overview, requests, actions, can_wait)
            results = [r.model_dump(mode="json") for r in overview.results]
            await turn.actions.note("debrief", {"results": results, "problem": problem})
            if problem is None:
                left_over = checks.skipped(overview, requests)
                if left_over and state["tries"] < _MAX_TRIES:
                    return {"left_over": left_over}
                self._keep_waiting(turn, checks.unfinished(overview))
                return {"reply": overview.reply.strip()}
        log.warning("meals_debrief_replaced")
        self._keep_waiting(turn)
        return {"reply": checks.from_log(requests, actions, stopped=False) or reply}


def build_meals_graph(
    client: LiteLLMClient, tools: MealsTools, allowed: Collection[str], book: RecipeBook
) -> CompiledStateGraph:
    steps = _Steps(client, tools, allowed, book)
    graph = StateGraph(TurnState)
    graph.add_node("read_requests", steps.read_requests)
    graph.add_node("work", steps.work)
    graph.add_node("debrief", steps.debrief)
    graph.set_entry_point("read_requests")
    graph.add_conditional_edges(
        "read_requests", lambda s: END if s.get("finished") else "work", ["work", END]
    )
    graph.add_edge("work", "debrief")
    graph.add_conditional_edges(
        "debrief", lambda s: "work" if s.get("left_over") else END, ["work", END]
    )
    return graph.compile()
