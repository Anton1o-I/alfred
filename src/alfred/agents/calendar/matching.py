"""Finds which real event a delete or update is about. Shared by both."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from typing import TYPE_CHECKING, Any, Literal
from zoneinfo import ZoneInfo

import structlog

from alfred.agents.calendar.schemas import EventMatchDecision
from alfred.agents.calendar.specialists import add_usage
from alfred.agents.calendar.state import CalendarState
from alfred.prompts import load_prompt

if TYPE_CHECKING:
    from alfred.agents.calendar.specialists import SpecialistPair

log = structlog.get_logger()

Verb = Literal["delete", "update"]
_SEARCH_DAYS = 30  # how far ahead to look when no date was given
_SEARCHED_FIELDS = ("summary", "location", "description")

# Words that say what to do or when, but not which event.
_STOPWORDS = frozenset({
    "a", "afternoon", "all", "an", "and", "appointment", "at", "cancel", "delete", "drop",
    "evening", "event", "every", "for", "fri", "friday", "from", "i", "in", "is", "kill", "last",
    "me", "meeting", "midnight", "mon", "monday", "month", "months", "morning", "my", "next",
    "night", "noon", "of", "on", "or", "remove", "sat", "saturday", "scrap", "sun", "sunday",
    "that", "the", "this", "thu", "thur", "thurs", "thursday", "to", "today", "tomorrow", "tonight",
    "tue", "tues", "tuesday", "wed", "wednesday", "week", "weekend", "weeks", "with", "year",
    "years", "yesterday", "your",
})


@dataclass(frozen=True)
class EventMatcher:
    calendar: Any  # CalendarClient or a stand-in
    matcher: SpecialistPair[EventMatchDecision]

    def candidates(self, target: dict[str, Any], timezone_name: str, verb: Verb) -> dict[str, Any]:
        """Every event on the day given, or in the next 30 days if none was."""
        tz = ZoneInfo(timezone_name)
        date_hint = target.get("date_hint_iso")
        if date_hint:
            try:
                day = datetime.fromisoformat(date_hint).date()
            except ValueError:
                day = datetime.now(tz).date()
            time_min = datetime.combine(day, time.min, tzinfo=tz)
            time_max = time_min + timedelta(days=1)
        else:
            time_min = datetime.now(tz)
            time_max = time_min + timedelta(days=_SEARCH_DAYS)
        found = [
            {
                "id": raw.get("id"),
                "summary": raw.get("summary", "Untitled"),
                "location": raw.get("location"),
                "description": raw.get("description"),
                "start": (raw.get("start") or {}).get("dateTime"),
                "end": (raw.get("end") or {}).get("dateTime"),
                "recurrence": raw.get("recurrence"),
            }
            for raw in self.calendar.list_events(time_min=time_min, time_max=time_max)
        ]
        log.info(f"calendar_{verb}_candidates", window_events=len(found), date_hint=date_hint)
        return {"matching_events": found}

    async def decide(
        self, state: CalendarState, target: dict[str, Any], verb: Verb
    ) -> dict[str, Any]:
        """Choose a candidate and say how sure we are.

        One event containing every keyword wins outright, without asking the
        model. If several do, the model's "high" is lowered to "medium", so the
        person confirms before anything changes.
        """
        events = state.get("matching_events") or []
        if not events:
            log.info("calendar_match_no_candidates", intent_kind=verb)
            return _decision("none", None, "No events in the searched window.")
        wanted = target.get("intent_summary") or ""
        by_keyword = keyword_matches(wanted, events)
        if len(by_keyword) == 1:
            match = by_keyword[0]
            log.info("calendar_match_slam_dunk", intent_kind=verb, uid=(match.get("id") or "")[:40])
            why = f"Single match: all keywords from '{wanted}' appear in '{match.get('summary')}'."
            return _decision("high", match.get("id"), why)
        return await self._ask_model(state, target, events, len(by_keyword), verb)

    async def _ask_model(
        self,
        state: CalendarState,
        target: dict[str, Any],
        events: Sequence[dict[str, Any]],
        keyword_count: int,
        verb: Verb,
    ) -> dict[str, Any]:
        prompt = load_prompt("calendar.match").fill(
            verb=verb,
            intent_summary=target.get("intent_summary") or "(no summary)",
            date_hint=target.get("date_hint_iso") or "(none given)",
            email_body=state["email_body"],
            candidates_block="\n".join(_candidate_line(e) for e in events),
        )
        agent, model = self.matcher.pick(state)
        try:
            result = await agent.run(prompt)
        except Exception as e:  # noqa: BLE001
            log.error("calendar_match_reason_failed", intent_kind=verb, error=str(e))
            return _decision("none", None, f"reasoning failed: {e}")
        confidence, why = result.output.confidence, result.output.reasoning
        if confidence == "high" and keyword_count > 1:
            confidence = "medium"
            why += (
                f" (Multiple events match — {keyword_count} candidates. "
                f"Please confirm before I {verb}.)"
            )
        log.info(
            "calendar_match_decision",
            intent_kind=verb,
            confidence=confidence,
            event_id=(result.output.event_id or "")[:40],
            reasoning=why[:120],
            keyword_matches=keyword_count,
            model=model,
        )
        return {
            **_decision(confidence, result.output.event_id, why),
            **add_usage(state, result.usage()),
        }


def keyword_matches(wanted: str, events: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Events whose title, place or notes contain every distinctive word."""
    words = {w for w in re.findall(r"\b[a-z]{3,}\b", wanted.lower()) if w not in _STOPWORDS}
    if not words:
        return []
    return [
        e for e in events
        if all(w in " ".join(str(e.get(k) or "") for k in _SEARCHED_FIELDS).lower() for w in words)
    ]


def chosen_event(state: CalendarState) -> dict[str, Any] | None:
    """The candidate the decision names, or None if it names nothing we fetched."""
    uid = (state.get("match_decision") or {}).get("event_id")
    if not uid:
        return None
    event = next((e for e in state.get("matching_events") or [] if e.get("id") == uid), None)
    if event is None:
        log.warning("calendar_match_not_in_candidates", uid=uid)
    return event


def route_by_confidence(state: CalendarState, *, act: str, not_found: str) -> str:
    """Act when sure, ask when likely, otherwise say it wasn't found."""
    confidence = (state.get("match_decision") or {}).get("confidence", "none")
    log.info("calendar_match_route", next_if_sure=act, confidence=confidence)
    return {"high": act, "medium": "mark_needs_confirmation"}.get(confidence, not_found)


def _decision(confidence: str, event_id: str | None, reasoning: str) -> dict[str, Any]:
    return {
        "match_decision": {
            "confidence": confidence,
            "event_id": event_id,
            "reasoning": reasoning,
        }
    }


def _candidate_line(event: dict[str, Any]) -> str:
    place = f" · location: {event['location']}" if event.get("location") else ""
    notes = f" · notes: {event['description']}" if event.get("description") else ""
    when = f"{event['start']} – {event['end']}"
    return f"  - id={event['id']}  '{event['summary']}'  ({when}){place}{notes}"
