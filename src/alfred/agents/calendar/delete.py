"""Workflow steps for action=delete: read the request, find the event, remove it."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import structlog

from alfred.agents.calendar.matching import EventMatcher, chosen_event, route_by_confidence
from alfred.agents.calendar.outcomes import Outcome
from alfred.agents.calendar.specialists import add_usage
from alfred.agents.calendar.state import CalendarState, message_and_dates
from alfred.prompts import load_prompt

if TYPE_CHECKING:
    from alfred.agents.calendar.schemas import DeleteTarget
    from alfred.agents.calendar.specialists import SpecialistPair

log = structlog.get_logger()


@dataclass(frozen=True)
class DeleteSteps:
    calendar: Any  # CalendarClient or a stand-in
    parser: SpecialistPair[DeleteTarget]
    matcher: EventMatcher

    async def parse(self, state: CalendarState) -> dict[str, Any]:
        agent, model = self.parser.pick(state)
        prompt = load_prompt("calendar.delete").fill(**message_and_dates(state))
        try:
            result = await agent.run(prompt)
        except Exception as e:  # noqa: BLE001
            log.error("calendar_delete_parse_failed", error=str(e))
            return {
                "outcome": Outcome.DELETE_NOT_FOUND.value,
                "error_message": f"parse_error: {e}",
                "intent_kind": "delete",
            }
        target = result.output
        log.info(
            "calendar_delete_target_parsed",
            intent_summary=target.intent_summary,
            date_hint_iso=target.date_hint_iso,
            model=model,
        )
        return {
            "delete_target": target.model_dump(),
            "intent_kind": "delete",
            **add_usage(state, result.usage()),
        }

    async def find(self, state: CalendarState) -> dict[str, Any]:
        target = state.get("delete_target") or {}
        return self.matcher.candidates(target, state["timezone_name"], "delete")

    async def match(self, state: CalendarState) -> dict[str, Any]:
        return await self.matcher.decide(state, state.get("delete_target") or {}, "delete")

    async def remove(self, state: CalendarState) -> dict[str, Any]:
        event = chosen_event(state)
        if event is None:
            return await self.not_found(state)
        uid = event["id"]
        try:
            removed = self.calendar.delete_event(uid)
        except Exception as e:  # noqa: BLE001
            log.error("calendar_delete_failed", error=str(e), uid=uid)
            return {"outcome": Outcome.ERROR.value, "error_message": str(e)}
        if not removed:
            log.warning("calendar_delete_returned_false", uid=uid)
            return await self.not_found(state)
        return {
            "deleted_event": {
                "summary": event.get("summary"),
                "start_iso": event.get("start"),
                "end_iso": event.get("end"),
                "location": event.get("location"),
                "calendar_name": getattr(self.calendar, "_calendar_name", "") or "primary",
                "timezone": state["timezone_name"],
            },
            "outcome": Outcome.DELETED.value,
        }

    async def not_found(self, _state: CalendarState) -> dict[str, Any]:
        return {"outcome": Outcome.DELETE_NOT_FOUND.value}

    @staticmethod
    def after_match(state: CalendarState) -> str:
        if state.get("outcome") == Outcome.DELETE_NOT_FOUND.value:
            return "build_reply"  # the request couldn't be read
        return route_by_confidence(
            state, act="delete_event_action", not_found="mark_delete_not_found"
        )
