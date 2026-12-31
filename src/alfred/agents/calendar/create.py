"""Workflow steps for action=create: read the event, check it, book it."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

import structlog

from alfred.agents.calendar.outcomes import Outcome
from alfred.agents.calendar.specialists import add_usage
from alfred.agents.calendar.state import CalendarState, message_and_dates
from alfred.prompts import load_prompt

if TYPE_CHECKING:
    from alfred.agents.calendar.schemas import EventDraft
    from alfred.agents.calendar.specialists import SpecialistPair

log = structlog.get_logger()

_REQUIRED_FIELDS = ("title", "start_iso", "end_iso")


@dataclass(frozen=True)
class CreateSteps:
    calendar: Any  # CalendarClient or a stand-in
    parser: SpecialistPair[EventDraft]

    async def parse(self, state: CalendarState) -> dict[str, Any]:
        agent, model = self.parser.pick(state)
        prompt = load_prompt("calendar.create").fill(**message_and_dates(state))
        try:
            result = await agent.run(prompt)
        except Exception as e:  # noqa: BLE001
            log.error("calendar_event_parse_failed", error=str(e))
            return _incomplete([f"parse_error: {e}"])
        event = result.output
        log.info(
            "calendar_event_parsed",
            title=event.title,
            start_iso=event.start_iso,
            end_iso=event.end_iso,
            model=model,
        )
        return {"parsed_event": event.model_dump(), **add_usage(state, result.usage())}

    async def validate(self, state: CalendarState) -> dict[str, Any]:
        """Required fields and date format only.

        This deliberately doesn't check that the message "mentions" a date. A
        regex that did so rejected natural phrasing such as "June 17th".
        """
        event = state.get("parsed_event")
        if not event:
            return _incomplete(["no event parsed"])
        issues = [f"missing {field}" for field in _REQUIRED_FIELDS if not event.get(field)]
        if not issues:
            try:
                datetime.fromisoformat(event["start_iso"])
                datetime.fromisoformat(event["end_iso"])
            except ValueError as e:
                issues.append(f"invalid ISO datetime: {e}")
        if issues:
            log.info("calendar_validate_failed", issues=issues)
            return _incomplete(issues)
        return {}

    async def check_conflicts(self, state: CalendarState) -> dict[str, Any]:
        """Find overlapping events. The reply mentions them, but they don't block booking.

        Repeating events are skipped because they always overlap something eventually.
        """
        event = state["parsed_event"]
        if event.get("recurrence"):
            log.info("calendar_conflict_check_skipped", reason="recurring")
            return {"conflicts": []}
        start = datetime.fromisoformat(event["start_iso"])
        end = datetime.fromisoformat(event["end_iso"])
        existing = self.calendar.list_events(
            time_min=start - timedelta(minutes=1), time_max=end + timedelta(minutes=1)
        )
        conflicts = [c for raw in existing if (c := _overlap(raw, start, end))]
        log.info(
            "calendar_conflict_check",
            existing_in_window=len(existing),
            conflicts=len(conflicts),
        )
        return {"conflicts": conflicts}

    async def book(self, state: CalendarState) -> dict[str, Any]:
        event = state["parsed_event"]
        try:
            created = self.calendar.create_event(
                summary=event["title"],
                start=datetime.fromisoformat(event["start_iso"]),
                end=datetime.fromisoformat(event["end_iso"]),
                description=event.get("description"),
                location=event.get("location"),
                recurrence=event.get("recurrence"),
            )
        except Exception as e:  # noqa: BLE001
            log.error("calendar_create_failed", error=str(e))
            return {"outcome": Outcome.ERROR.value, "error_message": str(e)}
        return {
            "created_event": {
                "id": created.get("id"),
                "summary": created.get("summary") or event["title"],
                "start_iso": event["start_iso"],
                "end_iso": event["end_iso"],
                "location": event.get("location"),
                "description": event.get("description"),
                "recurrence": event.get("recurrence"),
                "calendar_name": getattr(self.calendar, "_calendar_name", "") or "primary",
                "timezone": state["timezone_name"],
                "potential_conflicts": state.get("conflicts", []),
            },
            "outcome": Outcome.CREATED.value,
        }

    @staticmethod
    def after_validate(state: CalendarState) -> str:
        if state.get("outcome") == Outcome.INCOMPLETE.value:
            return "build_reply"
        return "check_conflicts"


def _incomplete(issues: list[str]) -> dict[str, Any]:
    return {"outcome": Outcome.INCOMPLETE.value, "completeness_issues": issues}


def _overlap(raw: dict[str, Any], start: datetime, end: datetime) -> dict[str, Any] | None:
    """The event as the reply shows it, if it overlaps start to end."""
    raw_start = (raw.get("start") or {}).get("dateTime")
    raw_end = (raw.get("end") or {}).get("dateTime")
    if not raw_start or not raw_end:
        return None
    try:
        overlaps = (
            datetime.fromisoformat(raw_start) < end and datetime.fromisoformat(raw_end) > start
        )
    except ValueError:
        return None
    if not overlaps:
        return None
    return {"summary": raw.get("summary", "Untitled"), "start": raw_start, "end": raw_end}
