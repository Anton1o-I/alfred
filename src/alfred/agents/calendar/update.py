"""Workflow steps for action=update: read the change, find the event, apply it."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any

import structlog

from alfred.agents.calendar.icloud_client import EventPatch
from alfred.agents.calendar.matching import EventMatcher, chosen_event, route_by_confidence
from alfred.agents.calendar.outcomes import Outcome
from alfred.agents.calendar.specialists import add_usage
from alfred.agents.calendar.state import CalendarState, message_and_dates
from alfred.prompts import load_prompt

if TYPE_CHECKING:
    from alfred.agents.calendar.schemas import UpdateEventDraft
    from alfred.agents.calendar.specialists import SpecialistPair

log = structlog.get_logger()


@dataclass(frozen=True)
class UpdateSteps:
    calendar: Any  # CalendarClient or a stand-in
    parser: SpecialistPair[UpdateEventDraft]
    matcher: EventMatcher

    async def parse(self, state: CalendarState) -> dict[str, Any]:
        agent, model = self.parser.pick(state)
        prompt = load_prompt("calendar.update").fill(**message_and_dates(state))
        try:
            result = await agent.run(prompt)
        except Exception as e:  # noqa: BLE001
            log.error("calendar_update_parse_failed", error=str(e))
            return {
                "outcome": Outcome.UPDATE_NOT_FOUND.value,
                "error_message": f"parse_error: {e}",
                "intent_kind": "update",
            }
        draft = result.output
        log.info(
            "calendar_update_target_parsed",
            intent_summary=draft.target.intent_summary,
            has_change=draft.has_any_change(),
            model=model,
        )
        updates: dict[str, Any] = {
            "update_target": {
                "target": draft.target.model_dump(),
                "new_start": draft.new_start_iso,
                "new_end": draft.new_end_iso,
                "new_title": draft.new_title,
                "new_location": draft.new_location,
                "new_notes": draft.new_notes,
            },
            "intent_kind": "update",
            **add_usage(state, result.usage()),
        }
        if not draft.has_any_change():
            updates["outcome"] = Outcome.UPDATE_NO_CHANGE.value
        return updates

    async def find(self, state: CalendarState) -> dict[str, Any]:
        return self.matcher.candidates(_target(state), state["timezone_name"], "update")

    async def match(self, state: CalendarState) -> dict[str, Any]:
        return await self.matcher.decide(state, _target(state), "update")

    async def apply(self, state: CalendarState) -> dict[str, Any]:
        event = chosen_event(state)
        if event is None:
            return await self.not_found(state)
        uid = event["id"]
        try:
            patch = build_patch(state.get("update_target") or {}, event)
        except Exception as e:  # noqa: BLE001 — validation error
            log.error("calendar_update_patch_invalid", error=str(e), uid=uid)
            return {"outcome": Outcome.ERROR.value, "error_message": str(e)}
        if patch.is_empty():
            return {"outcome": Outcome.UPDATE_NO_CHANGE.value}
        if not hasattr(self.calendar, "update_event"):
            client = type(self.calendar).__name__
            log.error("calendar_update_not_supported_by_client", client_type=client)
            return {
                "outcome": Outcome.ERROR.value,
                "error_message": "This calendar provider does not support updates yet.",
            }
        try:
            updated = self.calendar.update_event(uid, patch=patch)
        except LookupError:
            log.warning("calendar_update_event_uid_missing", uid=uid)
            return await self.not_found(state)
        except Exception as e:  # noqa: BLE001
            log.error("calendar_update_failed", error=str(e), uid=uid)
            return {"outcome": Outcome.ERROR.value, "error_message": str(e)}
        return {
            "updated_event": self._describe(updated, event, state["timezone_name"]),
            "outcome": Outcome.UPDATED.value,
        }

    def _describe(
        self, updated: dict[str, Any], before: dict[str, Any], timezone_name: str
    ) -> dict[str, Any]:
        return {
            "summary": updated.get("summary") or before.get("summary"),
            "start_iso": (updated.get("start") or {}).get("dateTime") or before.get("start"),
            "end_iso": (updated.get("end") or {}).get("dateTime") or before.get("end"),
            "location": updated.get("location") or before.get("location"),
            "description": updated.get("description"),
            "calendar_name": getattr(self.calendar, "_calendar_name", "") or "primary",
            "timezone": timezone_name,
            "is_recurring": bool(before.get("recurrence")),
        }

    async def not_found(self, _state: CalendarState) -> dict[str, Any]:
        return {"outcome": Outcome.UPDATE_NOT_FOUND.value}

    @staticmethod
    def after_parse(state: CalendarState) -> str:
        stop = (Outcome.UPDATE_NO_CHANGE.value, Outcome.UPDATE_NOT_FOUND.value)
        return "build_reply" if state.get("outcome") in stop else "fetch_candidates_for_update"

    @staticmethod
    def after_match(state: CalendarState) -> str:
        if state.get("outcome") == Outcome.UPDATE_NOT_FOUND.value:
            return "build_reply"
        return route_by_confidence(
            state, act="update_event_action", not_found="mark_update_not_found"
        )


def build_patch(change: dict[str, Any], event: dict[str, Any]) -> EventPatch:
    """The fields to change. Moving only the start keeps the event's length."""
    start, end = _moment(change.get("new_start")), _moment(change.get("new_end"))
    if start and not end:
        old_start, old_end = _moment(event.get("start")), _moment(event.get("end"))
        if old_start and old_end:
            end = start + (old_end - old_start)
    return EventPatch(
        start=start,
        end=end,
        summary=change.get("new_title"),
        location=change.get("new_location"),
        description=change.get("new_notes"),
    )


def _target(state: CalendarState) -> dict[str, Any]:
    return (state.get("update_target") or {}).get("target") or {}


def _moment(value: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat(value) if value else None
    except ValueError:
        return None
