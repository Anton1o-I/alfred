"""Every tool call is logged as it happens, and the log decides what counts as done."""

from __future__ import annotations

from dataclasses import dataclass

import pytest
from pydantic_ai import Agent, ModelRetry
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.toolsets import FunctionToolset
from structlog.testing import capture_logs

from scaffold.storage.database import Database
from scaffold.tools.action_log import ActionKind, ActionLog, ActionStatus, ToolReport
from scaffold.tools.logged_toolset import LoggedToolset


@dataclass
class _Deps:
    actions: ActionLog


@pytest.fixture
async def db():
    database = Database(":memory:")
    await database.initialize()
    yield database
    await database.close()


def _agent(calls: list[tuple[str, dict]], ran: list[str], allowed: set[str]) -> Agent[_Deps, str]:
    """An agent whose model makes the given calls one by one and then says "ok"."""
    script = iter(calls)

    def model(_: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        offered.append({t.name for t in info.function_tools})
        step = next(script, None)
        return ModelResponse(parts=[ToolCallPart(*step) if step else TextPart("ok")])

    async def add(name: str) -> ToolReport:
        ran.append(name)
        return ToolReport(f"Added {name}.")

    async def look() -> ToolReport:
        ran.append("look")
        return ToolReport("Looked.")

    async def picky(name: str) -> ToolReport:
        if name == "bad":
            raise ModelRetry("Use another name.")
        return ToolReport("Fine.")

    async def breaks() -> ToolReport:
        raise RuntimeError("private text")

    offered: list[set[str]] = []
    change, lookup = ActionKind.CHANGE, ActionKind.LOOKUP
    tools = LoggedToolset(
        FunctionToolset([add, look, picky, breaks]),
        kinds={"add": change, "look": lookup, "picky": change, "breaks": change},
        allowed=allowed,
    )
    agent = Agent(FunctionModel(model), deps_type=_Deps, toolsets=[tools])
    agent.offered = offered  # type: ignore[attr-defined]
    return agent


ALL = {"add", "look", "picky", "breaks"}


async def test_calls_are_stored_and_kept_out_of_the_regular_log(db: Database) -> None:
    deps = _Deps(ActionLog(db, "meals", "req", "chat"))
    with capture_logs() as logs:
        await _agent([("add", {"name": "secret-milk"})], [], ALL).run("go", deps=deps)
    row = await db.fetch_one("SELECT * FROM agent_actions")
    assert (row["tool"], row["status"], row["summary"]) == ("add", "done", "Added secret-milk.")
    assert "secret-milk" in row["arguments"]
    assert "secret-milk" not in str(logs)
    assert deps.actions.done() == {"add"}


async def test_an_identical_call_is_not_run_again(db: Database) -> None:
    ran: list[str] = []
    deps = _Deps(ActionLog(db, "meals"))
    calls = [("add", {"name": "milk"})] * 2 + [("add", {"name": "eggs"})]
    await _agent(calls, ran, ALL).run("go", deps=deps)
    assert ran == ["milk", "eggs"]
    assert [a.status for a in deps.actions.actions] == ["done", "repeated", "done"]


async def test_a_tool_repeated_over_and_over_is_taken_away(db: Database) -> None:
    agent = _agent([("look", {})] * 3, [], ALL)
    await agent.run("go", deps=_Deps(ActionLog(db, "meals")))
    assert ["look" in offered for offered in agent.offered] == [True, True, True, False]


async def test_a_lookup_can_run_again_after_a_change(db: Database) -> None:
    ran: list[str] = []
    calls = [("look", {}), ("look", {}), ("add", {"name": "milk"}), ("look", {})]
    await _agent(calls, ran, ALL).run("go", deps=_Deps(ActionLog(db, "meals")))
    assert ran == ["look", "milk", "look"]


async def test_a_corrected_call_is_not_reported_as_a_failure(db: Database) -> None:
    deps = _Deps(ActionLog(db, "meals"))
    await _agent([("picky", {"name": "bad"}), ("picky", {"name": "good"})], [], ALL).run(
        "go", deps=deps
    )
    assert [a.status for a in deps.actions.actions] == ["corrected", "done"]
    assert [a.summary for a in deps.actions.worth_telling()] == ["Fine."]


async def test_a_crash_is_logged_without_its_text(db: Database) -> None:
    deps = _Deps(ActionLog(db, "meals"))
    with pytest.raises(RuntimeError):
        await _agent([("breaks", {})], [], ALL).run("go", deps=deps)
    row = await db.fetch_one("SELECT status, summary FROM agent_actions")
    assert row == {"status": "failed", "summary": "Breaks hit an error."}


async def test_tools_outside_the_allowlist_are_not_offered(db: Database) -> None:
    agent = _agent([], [], {"look"})
    await agent.run("go", deps=_Deps(ActionLog(db, "meals")))
    assert agent.offered == [{"look"}]


async def test_an_unfinished_call_still_shows(db: Database) -> None:
    await ActionLog(db, "meals").start("add", ActionKind.CHANGE, {"name": "milk"})
    row = await db.fetch_one("SELECT status FROM agent_actions")
    assert row["status"] == ActionStatus.STARTED


async def test_old_rows_are_deleted(db: Database) -> None:
    log = ActionLog(db, "meals")
    await log.start("old", ActionKind.CHANGE, {})
    await db.execute("UPDATE agent_actions SET started_at = datetime('now', '-31 days')")
    await log.start("new", ActionKind.CHANGE, {})
    await log.delete_old()
    assert [r["tool"] for r in await db.fetch_all("SELECT tool FROM agent_actions")] == ["new"]
