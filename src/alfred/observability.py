"""Arize Phoenix OpenTelemetry instrumentation setup."""

from __future__ import annotations

import os

import structlog

log = structlog.get_logger()


def init_observability(capture_content: bool = True) -> None:
    """Initialize OpenTelemetry tracing with Arize Phoenix.

    Call this once at application startup, before any LLM calls.
    Instruments LangChain/LangGraph and LiteLLM automatically.

    `capture_content=False` keeps spans, timings and token counts but leaves
    prompts and replies out of them. The chat process uses it.
    """
    endpoint = os.environ.get(
        "PHOENIX_COLLECTOR_ENDPOINT", "http://localhost:4317"
    )

    try:
        from openinference.instrumentation import TraceConfig
        from phoenix.otel import register

        tracer_provider = register(
            project_name="alfred",
            endpoint=endpoint,
        )

        trace_config = TraceConfig(
            hide_inputs=not capture_content, hide_outputs=not capture_content
        )

        # Instrument LangGraph (via LangChain instrumentor — LangGraph builds on it)
        from openinference.instrumentation.langchain import LangChainInstrumentor

        LangChainInstrumentor().instrument(
            tracer_provider=tracer_provider, config=trace_config
        )

        # Instrument the OpenAI SDK — every LLM call (local or cloud) goes
        # through LiteLLMClient → openai.AsyncOpenAI, so this captures all
        # of them with token counts, model name, and prompt/response payloads.
        from openinference.instrumentation.openai import OpenAIInstrumentor

        OpenAIInstrumentor().instrument(
            tracer_provider=tracer_provider, config=trace_config
        )

        # Pydantic AI ships with built-in OTel support; turning it on adds
        # per-agent and per-tool-call spans on top of the OpenAI spans.
        try:
            from pydantic_ai import Agent
            from pydantic_ai.models.instrumented import InstrumentationSettings

            Agent.instrument_all(InstrumentationSettings(include_content=capture_content))
        except (ImportError, AttributeError):
            pass

        log.info(
            "observability_initialized",
            endpoint=endpoint,
            project="alfred",
        )
    except ImportError as e:
        log.warning("observability_unavailable", error=str(e))
    except Exception as e:
        log.warning("observability_init_failed", error=str(e))
