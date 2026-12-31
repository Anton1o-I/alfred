"""A routine that is still running is skipped, not started twice."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from structlog.testing import capture_logs

from scaffold.http.server import _run_routine_safely
from scaffold.scheduler.registry import RoutineBusyError, RoutineRegistry


async def test_second_trigger_is_skipped_until_the_first_finishes() -> None:
    registry, release, runs = RoutineRegistry(), asyncio.Event(), []

    async def slow(_app: object) -> None:
        runs.append(1)
        await release.wait()

    registry.register("inbox", slow)
    app = SimpleNamespace(routine_registry=registry)
    first = asyncio.create_task(registry.dispatch(app, "inbox"))
    await asyncio.sleep(0)
    with pytest.raises(RoutineBusyError):
        await registry.dispatch(app, "inbox", "ignored-mode")
    with capture_logs() as logs:
        await _run_routine_safely(app, "inbox", None)
    assert [e["event"] for e in logs] == ["routine_skipped_busy"]
    release.set()
    await first
    await registry.dispatch(app, "inbox")
    assert len(runs) == 2


async def test_different_modes_can_overlap_and_a_crash_frees_the_slot() -> None:
    registry, release = RoutineRegistry(), asyncio.Event()

    async def slow(_app: object) -> None:
        await release.wait()

    async def broken(_app: object) -> None:
        raise ValueError

    registry.register_modes("briefing", {"daily": slow, "morning": broken})
    first = asyncio.create_task(registry.dispatch(None, "briefing", "daily"))
    await asyncio.sleep(0)
    for _ in range(2):
        with pytest.raises(ValueError):
            await registry.dispatch(None, "briefing", "morning")
    release.set()
    await first
