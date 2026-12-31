"""HTTP hooks that log oversized and rate-limited model requests.

Attached to the one client every model call goes through. Logs sizes, model
names and status codes only, never message text.
"""

from __future__ import annotations

import json

import httpx
import structlog

log = structlog.get_logger()

# Anthropic's Tier 1 cap is 30k input tokens a minute, so a few of these in a
# row is enough to hit it.
LARGE_REQUEST_TOKENS = 5_000
_BYTES_PER_TOKEN = 4  # rough average for English and JSON
_RATE_LIMITED = 429
_ERROR_STATUS = 400
_UPSTREAM_RATE_LIMIT = b"rate_limit_error"


def estimate_tokens(body: bytes) -> int:
    return len(body) // _BYTES_PER_TOKEN


def _model_of(request: httpx.Request) -> str:
    try:
        return str(json.loads(request.content)["model"])
    except (ValueError, KeyError, TypeError, httpx.RequestNotRead):
        return "unknown"


async def warn_if_large(request: httpx.Request) -> None:
    tokens = estimate_tokens(request.content)
    if tokens > LARGE_REQUEST_TOKENS:
        log.warning(
            "llm_request_large",
            model=_model_of(request),
            estimated_input_tokens=tokens,
            threshold=LARGE_REQUEST_TOKENS,
        )


async def log_if_rate_limited(response: httpx.Response) -> None:
    """The gateway can wrap a provider's 429 in a 500, so check the body too."""
    if response.status_code < _ERROR_STATUS:
        return
    body = await response.aread()
    if response.status_code == _RATE_LIMITED or _UPSTREAM_RATE_LIMIT in body:
        log.warning(
            "rate_limited",
            model=_model_of(response.request),
            status=response.status_code,
            retry_after=response.headers.get("retry-after"),
        )
