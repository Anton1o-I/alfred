"""Enums and constants for the Alfred system."""

from enum import StrEnum


class RequestSource(StrEnum):
    CLI = "cli"
    IMESSAGE = "imessage"
    SCHEDULER = "scheduler"
    REACTIVE = "reactive"
    EMAIL = "email"
    CHAT = "chat"


# Sources whose message text must never reach the audit log or the service
# logs. Email carries third-party content; chat promises that nothing said
# outlives the session.
CONTENT_REDACTED_SOURCES: frozenset[RequestSource] = frozenset(
    {RequestSource.EMAIL, RequestSource.CHAT}
)


def loggable_message(source: str, message: str) -> str:
    """A short slice of the message for logs, or a marker if it's private."""
    if source in CONTENT_REDACTED_SOURCES:
        return f"[redacted: source={source}]"
    return message[:80]


class AgentStatus(StrEnum):
    SUCCESS = "success"
    ERROR = "error"
    BUDGET_EXCEEDED = "budget_exceeded"
    TIMEOUT = "timeout"
    REFUSED = "refused"


class ModelPreference(StrEnum):
    LOCAL = "local"
    CLOUD = "cloud"
    AUTO = "auto"


class TopicPriority(StrEnum):
    HIGH = "high"
    NORMAL = "normal"
    LOW = "low"


class NotificationChannel(StrEnum):
    IMESSAGE = "imessage"
    EMAIL = "email"


class AuditEventType(StrEnum):
    TOOL_CALL = "tool_call"
    LLM_REQUEST = "llm_request"
    AGENT_DISPATCH = "agent_dispatch"
    BUDGET_CHECK = "budget_check"
    NOTIFICATION = "notification"
    ERROR = "error"


DEFAULT_MAX_TOKENS = 4096
DEFAULT_TIMEOUT_SECONDS = 60
DEFAULT_MAX_RETRIES = 3
MAX_TOOL_LOOP_ITERATIONS = 10
