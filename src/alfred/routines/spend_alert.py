"""Hourly check: email the primary user when AI spend passes a percentage of the limit."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import httpx
import structlog

if TYPE_CHECKING:
    from alfred.app import App
    from scaffold.budget.gateway import MonthlySpend

log = structlog.get_logger()

_RECIPIENT = "primary"


async def run_spend_alert(app: App) -> dict[str, Any]:
    try:
        month = await app.gateway_spend.this_month()
    except httpx.HTTPError as e:
        log.error("spend_check_failed", error_type=type(e).__name__)
        return {"status": "gateway_unavailable"}

    rows = await app.db.fetch_all(
        "SELECT percentage FROM spend_alerts WHERE month = ?", (month.month,)
    )
    already_sent = {row["percentage"] for row in rows}
    passed = [p for p in app.settings.budget.alert_percentages if month.percent >= p]
    new = [p for p in passed if p not in already_sent]
    if not new:
        return {"status": "ok", "percent": round(month.percent)}

    # A jump past several thresholds is one email, about the highest.
    subject, body = compose_alert(month)
    result = await app.notification_service.send_to_user(_RECIPIENT, body=body, subject=subject)
    if not result.success:
        log.error("spend_alert_not_sent", error=result.error)  # tried again next hour
        return {"status": "email_failed"}
    for percentage in new:
        await app.db.execute(
            "INSERT OR IGNORE INTO spend_alerts (month, percentage) VALUES (?, ?)",
            (month.month, percentage),
        )
    return {"status": "alerted", "percent": round(month.percent)}


def compose_alert(month: MonthlySpend) -> tuple[str, str]:
    resets = f"{month.resets_on:%B %-d}"
    amount = f"${month.spent:.2f} of ${month.limit:.2f}"
    if month.percent >= 100:
        subject = f"AI spend limit reached: {amount}"
        status = (
            f"Paid models are off until {resets}. Local models still work, so chat, chores "
            "and the calendar are fine. The research digest won't run."
        )
    else:
        subject = f"AI spend is at {month.percent:.0f}%: {amount}"
        status = f"Paid models stop at the limit. The count resets on {resets}."
    lines = [f"You've spent {amount} on paid AI models this month.", "", status]
    for label, amounts in (("By app", month.by_app), ("By model", month.by_model)):
        if amounts:
            lines += ["", f"{label}:", *(f"  {n}: ${d:.2f}" for n, d in amounts.items())]
    return subject, "\n".join(lines)
