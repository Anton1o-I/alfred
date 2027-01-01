"""A whole turn with a scripted model: what it may do, and what the user is told."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from alfred.agents.meals import graph
from alfred.agents.meals.agent import MealsAgent
from alfred.agents.meals.debrief import Debrief, Request, Requests
from alfred.agents.meals.household import MealsConfig
from alfred.agents.meals.interpret import MEALS_MODEL, ParsedIngredient, ParsedIngredients, Revision
from alfred.agents.meals.outcomes import Outcome, SkillName
from alfred.agents.meals.page_recipe import PageRecipe
from alfred.agents.meals.recipes import DraftStore, RecipeBook
from alfred.agents.meals.schemas import RecipeDraft
from scaffold.agents.base import AgentContext, AgentResult
from scaffold.integrations.web_page import PageError
from scaffold.routing import typed_models
from scaffold.routing.clients import LiteLLMClient
from scaffold.storage.database import Database

ALLOWED = yaml.safe_load(Path("config/agents.yaml").read_text())["meals"]["allowed_tools"]
LINK = "https://example.com/rice"
RICE = PageRecipe(title="Rice", servings=4, minutes=20, ingredients=["1 cup rice"], steps=["Boil"])
type Asked = tuple[str, SkillName | None]
type Step = str | tuple[str, dict[str, Any]] | Exception


@pytest.fixture
async def db():
    database = Database(":memory:")
    await database.initialize()
    yield database
    await database.close()


class _Chat:
    """The real agent around a scripted model."""

    def __init__(self, db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
        self.db = db
        self.steps: list[Step] = []
        self.asked: list[Request] = []
        self.debriefs: list[Debrief] = []
        self.models: set[str] = set()

        def chat_model(_: object, name: str) -> FunctionModel:
            self.models.add(name)
            return FunctionModel(self._answer)

        async def typed(prompt: Any, text: str, usage: object = None) -> Any:  # noqa: ARG001
            replies: dict[type, Callable[[], Any]] = {
                Requests: lambda: Requests(requests=self.asked),
                Debrief: lambda: self.debriefs.pop(0),
                Revision: lambda: Revision(servings=6),
                ParsedIngredients: lambda: ParsedIngredients(
                    ingredients=[ParsedIngredient(item="rice")]
                ),
            }
            return replies[prompt.output_type]()

        original = typed_models.TypedPrompt.__init__

        def init(prompt: Any, client: Any, text: str, output_type: type, *rest: Any) -> None:
            original(prompt, client, text, output_type, *rest)
            prompt.output_type = output_type

        monkeypatch.setattr(graph, "chat_model", chat_model)
        monkeypatch.setattr(typed_models, "chat_model", chat_model)
        monkeypatch.setattr(typed_models.TypedPrompt, "__init__", init)
        monkeypatch.setattr(typed_models.TypedPrompt, "run", typed)
        client = LiteLLMClient(base_url="http://localhost:1", api_key="unused")
        self.agent = MealsAgent(
            db, client, MealsConfig.load(Path("config")), ALLOWED, self._read_page
        )

    def _answer(self, _: list[ModelMessage], __: AgentInfo) -> ModelResponse:
        step = self.steps.pop(0)
        if isinstance(step, Exception):
            raise step
        return ModelResponse(
            parts=[TextPart(step) if isinstance(step, str) else ToolCallPart(*step)]
        )

    async def _read_page(self, url: str) -> PageRecipe:
        if url != LINK:
            raise PageError("I opened the page but found no recipe on it.")
        return RICE

    async def say(
        self, text: str, *steps: Step, asked: tuple[Asked, ...] = (), debriefs: tuple = (),
        needs_change: bool = True,
    ) -> AgentResult:
        self.steps, self.debriefs = list(steps), list(debriefs)
        self.asked = [Request(request=a, skill=s, needs_change=needs_change) for a, s in asked]
        return await self.agent.run(text, AgentContext(conversation_id="c", latest_message=text))

    async def titles(self) -> list[str]:
        return [r.title for r in await RecipeBook(self.db).find()]

    async def items(self) -> list[str]:
        return [r["item"] for r in await self.db.fetch_all("SELECT item FROM shopping_items")]


@pytest.fixture
def chat(db: Database, monkeypatch: pytest.MonkeyPatch) -> _Chat:
    return _Chat(db, monkeypatch)


def skill(name: str) -> Step:
    return ("load_skill", {"name": name})


def add(*names: str) -> Step:
    return ("add_items", {"items": [
        {"item": n, "quantity": None, "unit": "", "section": "other"} for n in names
    ]})  # fmt: skip


SAVE: Asked = ("save it", SkillName.SAVE_RECIPE)
IMPORT = (skill("save-recipe"), ("import_recipe", {"url": LINK}))


async def test_link_is_drafted_then_saved_after_a_yes(chat: _Chat) -> None:
    result = await chat.say(f"save {LINK}", *IMPORT, "Want me to save it?", asked=(SAVE,))
    assert result.data["outcome"] == Outcome.DRAFTED
    assert "• 1 cup rice" in result.message
    assert await chat.titles() == []
    result = await chat.say("looks good", ("save_draft", {}), "Saved the rice.")
    assert (result.message, await chat.titles()) == ("Saved the rice.", ["Rice"])


async def test_the_model_cannot_save_without_the_users_yes(chat: _Chat) -> None:
    await chat.say(f"save {LINK}", *IMPORT, ("save_draft", {}), "Save it?", asked=(SAVE,))
    assert await chat.titles() == []
    await chat.say("how long does it take", ("save_draft", {}), "20 minutes.")
    assert await chat.titles() == []


async def test_a_page_without_a_recipe_gives_no_draft(chat: _Chat, db: Database) -> None:
    bad = "https://example.com/story"
    overview = Debrief(
        reply="I couldn't find a recipe there.",
        results=[{"request": 1, "status": "not_done", "actions": [2]}],
    )
    result = await chat.say(
        f"save {bad}", skill("save-recipe"), ("import_recipe", {"url": bad}), "No luck there.",
        asked=(SAVE,), debriefs=(overview,),
    )  # fmt: skip
    assert result.data["outcome"] == Outcome.PARTIAL
    assert result.message == "I couldn't find a recipe there."
    assert await DraftStore(db).get("c") is None


async def test_only_links_the_user_sent_are_opened(chat: _Chat, db: Database) -> None:
    other = ("import_recipe", {"url": "https://evil.example/x"})
    await chat.say(f"save {LINK}", skill("save-recipe"), other, IMPORT[1], "Save it?")
    rows = await db.fetch_all("SELECT status FROM agent_actions WHERE tool = 'import_recipe'")
    assert [r["status"] for r in rows] == ["corrected", "done"]


async def test_a_link_has_to_be_opened_before_replying(chat: _Chat) -> None:
    result = await chat.say(f"is {LINK} ok for Sam?", "Sure, it's fine.", *IMPORT, "It's rice.")
    assert result.message.startswith("It's rice.")


async def test_claiming_a_change_without_a_tool_is_sent_back(chat: _Chat) -> None:
    result = await chat.say(
        "we need milk", "I've put milk on your list!", skill("shopping-list"), add("milk"),
        "Added milk.", asked=(("add milk", SkillName.SHOPPING_LIST),),
    )  # fmt: skip
    assert (result.message, await chat.items()) == ("Added milk.", ["milk"])


async def _save_rice(chat: _Chat) -> None:
    await RecipeBook(chat.db).save(RecipeDraft(title="Rice", ingredients=[], steps=[]))


@pytest.mark.parametrize(("answer", "left"), [("yes", []), ("ok what about milk", ["Rice"])])
async def test_delete_waits_for_a_clear_yes(chat: _Chat, answer: str, left: list[str]) -> None:
    await _save_rice(chat)
    delete = ("delete_recipe", {"recipe_id": "rice"})
    result = await chat.say("delete the rice", skill("saved-recipes"), delete, "Are you sure?")
    assert result.message.endswith("Delete Rice? Say yes to confirm.")
    assert await chat.titles() == ["Rice"]
    await chat.say(answer, "What about it?")
    assert await chat.titles() == left


async def test_a_crash_partway_says_what_was_done(chat: _Chat) -> None:
    result = await chat.say(
        "add milk and delete the rice", skill("shopping-list"), add("milk"),
        RuntimeError("private text"),
        asked=(("add milk", SkillName.SHOPPING_LIST), ("delete the rice", None)),
    )  # fmt: skip
    assert result.data["outcome"] == Outcome.ERROR
    assert "Done:\n• Added milk to the shopping list." in result.message
    assert "• delete the rice" in result.message
    assert "private" not in result.message


async def test_a_skipped_request_gets_a_second_try(chat: _Chat) -> None:
    def overview(reply: str, *second: int) -> Debrief:
        status = "done" if second else "not_done"
        return Debrief(
            reply=reply,
            results=[
                {"request": 1, "status": "done", "actions": [2]},
                {"request": 2, "status": status, "actions": list(second)},
            ],
        )

    result = await chat.say(
        "add milk, and Sam hates olives", skill("shopping-list"), add("milk"), "Added milk.",
        skill("food-rules"),
        ("set_preference", {"kind": "dislike", "subject": "olives", "person": "Sam"}), "Noted.",
        asked=(("add milk", SkillName.SHOPPING_LIST), ("note Sam dislikes olives", None)),
        debriefs=(overview("Added milk, but not the olives."), overview("Both are done.", 4)),
    )  # fmt: skip
    assert result.message == "Both are done."
    assert result.data["outcome"] == Outcome.DONE


async def test_the_list_waits_for_the_yes_and_then_happens(chat: _Chat) -> None:
    both = (SAVE, ("put it on the list", SkillName.SHOPPING_LIST))

    def overview(reply: str, first: dict, second: dict) -> Debrief:
        return Debrief(reply=reply, results=[{"request": 1, **first}, {"request": 2, **second}])

    wait = {"status": "waiting", "actions": []}
    await chat.say(
        f"save {LINK} and put it on my list", *IMPORT, "Save it?",
        asked=both, debriefs=(overview("Both need your yes.", wait, wait),),
    )  # fmt: skip
    done = {"status": "done"}
    result = await chat.say(
        "yes", ("save_draft", {}), ("add_recipe_to_list", {"recipe_id": "rice"}), "All set.",
        debriefs=(overview("Saved, and it's on the list.", {**done, "actions": [1]},
                           {**done, "actions": [2]}),),
    )  # fmt: skip
    assert result.message == "Saved, and it's on the list."
    assert (await chat.titles(), await chat.items()) == (["Rice"], ["rice"])


async def test_an_overview_that_never_matches_is_replaced(chat: _Chat) -> None:
    wrong = Debrief(reply="All done!", results=[])
    result = await chat.say(
        "add milk and eggs, get the bread off", skill("shopping-list"), add("milk", "eggs"),
        ("check_items", {"names": ["bread"]}), "All done!",
        asked=(
            ("add milk and eggs", SkillName.SHOPPING_LIST),
            ("check off bread", SkillName.SHOPPING_LIST),
        ), debriefs=(wrong, wrong),
    )  # fmt: skip
    assert "Done:\n• Added milk and eggs to the shopping list." in result.message
    assert "Not done:\n• I didn't see bread on the list." in result.message


async def test_a_saved_link_is_shown_and_a_party_is_sized_as_one(chat: _Chat) -> None:
    beef = dict(original="2 lb beef", item="beef", quantity=2, unit="lb", is_protein=True)
    draft = RecipeDraft(title="Stew", servings=4, ingredients=[beef], steps=[], source_text=LINK)
    await RecipeBook(chat.db).save(draft)
    read = ("read_recipe", {"recipe_id": "Stew", "people": 12, "show_user": True})
    result = await chat.say("show the stew for a party of 12", read, "Here you go.")
    assert "• 6 lb beef" in result.message
    assert f"From: {LINK}" in result.message


async def test_giving_up_without_trying_gets_every_skill(chat: _Chat) -> None:
    result = await chat.say(
        "what serving sizes do you have?", "I can't look that up.",
        ("list_food_rules", {"show_user": True}), "Here they are.",
        asked=(("show the serving sizes", SkillName.SAVED_RECIPES),), needs_change=False,
    )  # fmt: skip
    assert "Home: 0.33 lb" in result.message


async def test_a_change_sent_with_a_link_is_made_right_away(chat: _Chat) -> None:
    done = Debrief(
        reply="It now serves 6.",
        results=[
            {"request": 1, "status": "done", "actions": [1]},
            {"request": 2, "status": "done", "actions": [2]},
        ],
    )
    result = await chat.say(
        f"save {LINK} but make it serve 6", *IMPORT, "Shall I change it?",
        ("change_draft", {"change": "make it serve 6"}), "It now serves 6.",
        asked=(SAVE, ("make it serve 6", SkillName.SAVE_RECIPE)), debriefs=(done,),
    )  # fmt: skip
    assert "Rice (serves 6" in result.message


async def test_one_edit_can_cover_two_corrections(chat: _Chat) -> None:
    await chat.say(f"save {LINK}", *IMPORT, "Save it?", asked=(SAVE,))
    both = Debrief(
        reply="Both are changed.",
        results=[{"request": n, "status": "done", "actions": [1]} for n in (1, 2)],
    )
    result = await chat.say(
        "it serves 6 and takes 6 minutes",
        ("change_draft", {"change": "serves 6, takes 6 minutes"}), "Both are changed.",
        asked=(("serves 6", SkillName.SAVE_RECIPE), ("takes 6 minutes", SkillName.SAVE_RECIPE)),
        debriefs=(both,),
    )  # fmt: skip
    assert result.data["outcome"] == Outcome.DRAFTED


async def test_a_title_the_model_repeats_is_cut(chat: _Chat) -> None:
    draft = RecipeDraft(title="Stew", servings=4, ingredients=[], steps=["Simmer"])
    await RecipeBook(chat.db).save(draft)
    read = ("read_recipe", {"recipe_id": "stew", "show_user": True})
    result = await chat.say("show the stew", read, "Stew (serves 4)")
    assert result.message.count("Stew") == 1


async def test_a_list_the_model_writes_out_is_shown_once(chat: _Chat) -> None:
    repeated = "Here it is.\n\nRice\n• 1 cup rice\nSave it?"
    result = await chat.say(f"save {LINK}", *IMPORT, repeated)
    assert result.message.startswith("Here it is.\n\nRice (serves 4, 20 min)")
    assert result.message.count("• 1 cup rice") == 1


def test_only_the_local_model_is_used(chat: _Chat) -> None:
    assert chat.models == {MEALS_MODEL} == {"local-strong"}


def test_config_lists_every_tool_and_nothing_unknown(chat: _Chat, db: Database) -> None:
    with pytest.raises(ValueError, match="email_recipe"):
        MealsAgent(
            db, LiteLLMClient(base_url="http://localhost:1", api_key="unused"),
            MealsConfig.load(Path("config")), ["email_recipe"],
        )  # fmt: skip
