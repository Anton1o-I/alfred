"""Reads what the model gateway has spent. It counts every app, and enforces the limit."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, date, datetime
from typing import Any

import httpx
from pydantic import BaseModel

_TEAM = "homelab"  # setup_keys.py in llm-gateway creates it
_PAGE_SIZE = 100


class MonthlySpend(BaseModel):
    """Dollars spent since the first of the month, in UTC like the gateway."""

    month: str  # "2027-01"
    spent: float
    limit: float
    resets_on: date
    by_app: dict[str, float]
    by_model: dict[str, float]

    @property
    def percent(self) -> float:
        return 100 * self.spent / self.limit if self.limit else 0.0


class GatewaySpend:
    def __init__(
        self,
        base_url: str,
        api_key: str,
        today: Callable[[], date] = lambda: datetime.now(UTC).date(),
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._base_url = base_url
        self._api_key = api_key
        self._today = today
        self._transport = transport

    async def this_month(self) -> MonthlySpend:
        today = self._today()
        async with httpx.AsyncClient(
            base_url=self._base_url,
            headers={"Authorization": f"Bearer {self._api_key}"},
            timeout=15,
            transport=self._transport,
        ) as client:
            team = (await _get(client, "/team/info", team_id=_TEAM))["team_info"]
            days = await _daily_activity(client, today.replace(day=1), today)
        return MonthlySpend(
            month=f"{today:%Y-%m}",
            spent=team["spend"],
            limit=team["max_budget"] or 0.0,
            resets_on=datetime.fromisoformat(team["budget_reset_at"]).date(),
            by_app=_totals(days, "api_keys", _app_name),
            by_model=_totals(days, "models", lambda key, _: key),
        )


async def _get(client: httpx.AsyncClient, path: str, **params: Any) -> dict[str, Any]:
    response = await client.get(path, params=params)
    response.raise_for_status()
    return response.json()


async def _daily_activity(
    client: httpx.AsyncClient, start: date, end: date
) -> list[dict[str, Any]]:
    """Every page of it. A day can be split across two pages."""
    days: list[dict[str, Any]] = []
    page = 1
    while True:
        reply = await _get(
            client,
            "/team/daily/activity",
            team_ids=_TEAM,
            start_date=start.isoformat(),
            end_date=end.isoformat(),
            page=page,
            page_size=_PAGE_SIZE,
        )
        days += reply["results"]
        if not reply["metadata"]["has_more"]:
            return days
        page += 1


def _app_name(key: str, entry: dict[str, Any]) -> str:
    return (entry.get("metadata") or {}).get("key_alias") or key[:8]


def _totals(
    days: list[dict[str, Any]], group: str, name: Callable[[str, dict[str, Any]], str]
) -> dict[str, float]:
    """Dollars per name over all days, largest first. Free models are left out."""
    out: dict[str, float] = {}
    for day in days:
        for key, entry in day["breakdown"].get(group, {}).items():
            label = name(key, entry)
            out[label] = out.get(label, 0.0) + entry["metrics"]["spend"]
    return dict(sorted(((k, v) for k, v in out.items() if v > 0), key=lambda kv: -kv[1]))
