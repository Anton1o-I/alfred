"""Reading spend from the gateway, with the gateway faked."""

from __future__ import annotations

from datetime import date
from typing import Any

import httpx

from scaffold.budget.gateway import GatewaySpend


def _day(model: str, alias: str | None, dollars: float) -> dict[str, Any]:
    metrics = {"metrics": {"spend": dollars}}
    return {
        "date": "2027-01-02",
        "breakdown": {
            "models": {model: metrics},
            "api_keys": {"0123456789abcdef": {**metrics, "metadata": {"key_alias": alias}}},
        },
    }


async def test_adds_up_every_page_and_leaves_out_free_models() -> None:
    pages = [
        [_day("sonnet", "alfred", 1.0), _day("qwen", "alfred", 0.0)],
        [_day("sonnet", "alfred", 2.0), _day("gpt", None, 4.0)],
    ]
    asked: list[dict[str, str]] = []

    def reply(request: httpx.Request) -> httpx.Response:
        params = dict(request.url.params)
        assert request.headers["Authorization"] == "Bearer reader"
        if request.url.path == "/team/info":
            team = {"spend": 7.0, "max_budget": 20.0, "budget_reset_at": "2027-02-01T00:00:00Z"}
            return httpx.Response(200, json={"team_info": team})
        asked.append(params)
        page = int(params["page"])
        more = {"has_more": page < len(pages)}
        return httpx.Response(200, json={"results": pages[page - 1], "metadata": more})

    spend = GatewaySpend(
        "http://gateway", "reader", lambda: date(2027, 1, 15), httpx.MockTransport(reply)
    )
    month = await spend.this_month()

    assert [a["page"] for a in asked] == ["1", "2"]
    assert (asked[0]["start_date"], asked[0]["end_date"]) == ("2027-01-01", "2027-01-15")
    assert (month.month, month.spent, month.percent) == ("2027-01", 7.0, 35.0)
    assert month.resets_on == date(2027, 2, 1)
    assert list(month.by_model.items()) == [("gpt", 4.0), ("sonnet", 3.0)]
    assert month.by_app == {"01234567": 4.0, "alfred": 3.0}
