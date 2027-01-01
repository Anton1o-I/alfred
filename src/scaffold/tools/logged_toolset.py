"""Wraps an agent's tools so every call is allowed, logged and not repeated.

It sits around the whole toolset, so a tool added later is covered without
doing anything, and the model has no way past it.
"""

from __future__ import annotations

import json
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

from pydantic_ai import ModelRetry, RunContext
from pydantic_ai.toolsets import WrapperToolset
from pydantic_ai.toolsets.abstract import ToolsetTool

from scaffold.tools.action_log import ActionKind, ActionLog, ActionStatus, ToolReport

_REPEATS_ALLOWED = 2


class HasActionLog(Protocol):
    """What a turn's dependencies need to offer."""

    @property
    def actions(self) -> ActionLog: ...


@dataclass
class LoggedToolset[DepsT: HasActionLog](WrapperToolset[DepsT]):
    """Every wrapped tool must return a `ToolReport` and have a kind in `kinds`."""

    kinds: Mapping[str, ActionKind] = field(default_factory=dict)
    allowed: Collection[str] = ()

    async def get_tools(self, ctx: RunContext[DepsT]) -> dict[str, ToolsetTool[DepsT]]:
        tools = await super().get_tools(ctx)
        stuck_on = _stuck_on(ctx.deps.actions)
        return {n: t for n, t in tools.items() if n in self.allowed and n != stuck_on}

    async def call_tool(
        self, name: str, tool_args: dict[str, Any], ctx: RunContext[DepsT], tool: ToolsetTool[DepsT]
    ) -> Any:
        log, kind = ctx.deps.actions, self.kinds[name]
        if earlier := _same_call(log, name, kind, tool_args):
            action = await log.start(name, kind, tool_args)
            await log.finish(action, ActionStatus.REPEATED, "")
            return f"You already did this: {earlier} Go on to what's left, or reply."
        action = await log.start(name, kind, tool_args)
        try:
            report = await super().call_tool(name, tool_args, ctx, tool)
        except ModelRetry as e:
            await log.finish(action, ActionStatus.CORRECTED, e.message)
            raise
        except Exception:
            await log.finish(action, ActionStatus.FAILED, f"{_words(name)} hit an error.")
            raise
        assert isinstance(report, ToolReport), f"{name} must return a ToolReport"
        await log.finish(action, report.status, report.summary)
        reply = {"status": report.status.value, "summary": report.summary}
        return reply if report.data is None else {**reply, "data": report.data}


def _stuck_on(log: ActionLog) -> str | None:
    """A tool the model keeps repeating. Taking it away for a moment ends the loop."""
    last = log.actions[-_REPEATS_ALLOWED:]
    repeated = len(last) == _REPEATS_ALLOWED and all(
        a.status is ActionStatus.REPEATED and a.tool == last[0].tool for a in last
    )
    return last[0].tool if repeated else None


def _words(tool_name: str) -> str:
    return tool_name.replace("_", " ").capitalize()


def _same_call(
    log: ActionLog, name: str, kind: ActionKind, arguments: dict[str, Any]
) -> str | None:
    """The summary of an identical call this turn. A lookup may run again after a change."""
    wanted = json.dumps(arguments, sort_keys=True, default=str)
    for action in reversed(log.actions):
        if action.status in (ActionStatus.CORRECTED, ActionStatus.REPEATED):
            continue
        if action.tool == name and wanted == json.dumps(
            action.arguments, sort_keys=True, default=str
        ):
            return action.summary or _words(name)
        if action.kind is ActionKind.CHANGE and kind is ActionKind.LOOKUP:
            return None
    return None
