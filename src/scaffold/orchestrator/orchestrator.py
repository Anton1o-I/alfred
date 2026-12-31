"""High-level orchestrator interface wrapping the LangGraph graph."""

from __future__ import annotations

import structlog

from scaffold.agents.registry import AgentRegistry
from scaffold.audit.logger import AuditLogger
from scaffold.budget.policies import BudgetPolicy
from scaffold.budget.tracker import BudgetTracker
from scaffold.core.constants import AgentStatus, loggable_message
from scaffold.core.models import AgentRequest, AgentResponse
from scaffold.notifications.service import NotificationService
from scaffold.orchestrator.graph import build_orchestrator_graph
from scaffold.orchestrator.progress import ProgressCallback, ProgressEvent
from scaffold.orchestrator.state import OrchestratorState
from scaffold.routing.clients import LiteLLMClient

log = structlog.get_logger()


class Orchestrator:
    """Central dispatcher wrapping the LangGraph orchestrator graph."""

    def __init__(
        self,
        client: LiteLLMClient,
        registry: AgentRegistry,
        budget_policy: BudgetPolicy,
        budget_tracker: BudgetTracker,
        audit_logger: AuditLogger,
        notification_service: NotificationService,
        router_prompt: str,
        intent_classifier_model: str = "local-default",
    ) -> None:
        graph = build_orchestrator_graph(
            client=client,
            registry=registry,
            budget_policy=budget_policy,
            budget_tracker=budget_tracker,
            audit_logger=audit_logger,
            notification_service=notification_service,
            router_prompt=router_prompt,
            intent_classifier_model=intent_classifier_model,
        )
        self._graph = graph.compile()
        self._registry = registry

    async def handle(
        self,
        request: AgentRequest,
        on_progress: ProgressCallback | None = None,
    ) -> AgentResponse:
        """Process an incoming request through the orchestrator graph.

        `on_progress`, if given, is called as each node starts, including
        nodes inside the agent's own graph.
        """
        initial_state: OrchestratorState = {
            "user_message": request.user_message,
            "latest_message": request.latest_message or request.user_message,
            "conversation_id": request.conversation_id or "",
            "previous_agent": request.previous_agent or "",
            "source": request.source,
            "user_id": request.user_id or "",
            "request_id": request.request_id,
            "should_notify": request.source in ("scheduler", "imessage", "webhook"),
        }

        log.info(
            "orchestrator_handle",
            request_id=request.request_id[:8],
            source=request.source,
            message_preview=loggable_message(request.source, request.user_message),
        )

        if on_progress is None:
            result = await self._graph.ainvoke(initial_state)
        else:
            result = await self._run_with_progress(initial_state, on_progress)

        status_map = {
            "success": AgentStatus.SUCCESS,
            "error": AgentStatus.ERROR,
            "budget_exceeded": AgentStatus.BUDGET_EXCEEDED,
            "timeout": AgentStatus.TIMEOUT,
        }

        return AgentResponse(
            request_id=request.request_id,
            agent_name=result.get("target_agent", "orchestrator"),
            status=status_map.get(result.get("status", "error"), AgentStatus.ERROR),
            message=result.get("agent_response", "No response generated."),
            metadata={
                "routing_reasoning": result.get("routing_reasoning", ""),
                "budget_reason": result.get("budget_reason", ""),
                "notification_sent": result.get("notification_sent", False),
            },
            data=result.get("agent_data", {}) or {},
        )

    async def _run_with_progress(
        self, initial_state: OrchestratorState, on_progress: ProgressCallback
    ) -> OrchestratorState:
        """Run the graph like `ainvoke`, reporting each node as it starts."""
        state = initial_state
        async for namespace, mode, payload in self._graph.astream(
            initial_state, stream_mode=["tasks", "values"], subgraphs=True
        ):
            nested = bool(namespace)
            if mode == "values":
                if not nested:
                    state = payload
            elif "input" in payload:  # start events carry input; finish events carry result
                on_progress(
                    ProgressEvent(
                        node=payload["name"],
                        agent=state.get("target_agent", ""),
                        nested=nested,
                    )
                )
        return state
