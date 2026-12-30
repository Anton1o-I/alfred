"""Regression tests for alfred-scheduler's run_routine.

Covers a structlog crash: run_routine logged `status="success"` and then
spread the routine's own result dict into the same log.info call. Any
routine returning a result with a "status" key (inbox's does) collided
with that kwarg and raised TypeError, which APScheduler reported as the
job failing even though the routine itself had already succeeded.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from alfred.scheduler.runner import run_routine
from scaffold.core.config import ScheduledTaskConfig
from scaffold.scheduler.registry import RoutineRegistry


def _task(
    name: str = "inbox_poll", agent_name: str = "inbox", message: str = ""
) -> ScheduledTaskConfig:
    return ScheduledTaskConfig(name=name, cron="* * * * *", agent_name=agent_name, message=message)


@pytest.mark.asyncio
async def test_result_with_status_key_does_not_crash_logging(caplog) -> None:
    """A routine returning {"status": ...} must not raise in run_routine."""
    registry = RoutineRegistry()

    async def fake_inbox(app) -> dict:
        return {"status": "skipped", "reason": "not_configured"}

    registry.register("inbox", fake_inbox)
    app = SimpleNamespace(routine_registry=registry)

    # Must not raise — this is the exact shape that crashed structlog before.
    await run_routine(app, _task())


@pytest.mark.asyncio
async def test_routine_status_wins_over_default() -> None:
    """The routine's own status should be the one logged, not a hardcoded 'success'."""
    import structlog

    registry = RoutineRegistry()

    async def fake_inbox(app) -> dict:
        return {"status": "skipped", "reason": "not_configured"}

    registry.register("inbox", fake_inbox)
    app = SimpleNamespace(routine_registry=registry)

    with structlog.testing.capture_logs() as events:
        await run_routine(app, _task())

    finish_events = [e for e in events if e.get("event") == "routine_finish"]
    assert finish_events, "expected a routine_finish log event"
    assert finish_events[-1]["status"] == "skipped"


@pytest.mark.asyncio
async def test_single_shot_routine_does_not_pass_a_mode() -> None:
    """A single-shot routine's task.message should not trigger routine_mode_ignored."""
    import structlog

    registry = RoutineRegistry()

    async def fake_inbox(app) -> dict:
        return {"status": "success"}

    registry.register("inbox", fake_inbox)
    app = SimpleNamespace(routine_registry=registry)

    with structlog.testing.capture_logs() as events:
        await run_routine(app, _task(message="Poll inbox for inbound emails"))

    assert not [e for e in events if e.get("event") == "routine_mode_ignored"]


@pytest.mark.asyncio
async def test_mode_bearing_routine_still_receives_its_mode() -> None:
    """Mode-bearing routines (e.g. briefing) must still get their mode passed through."""
    registry = RoutineRegistry()
    received: list[str] = []

    async def morning(app) -> dict:
        received.append("morning")
        return {"status": "success"}

    registry.register_modes("briefing", {"morning": morning})
    app = SimpleNamespace(routine_registry=registry)

    await run_routine(app, _task(agent_name="briefing", message="morning"))
    assert received == ["morning"]
