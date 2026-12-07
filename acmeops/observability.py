"""Structured JSON logging, OpenTelemetry tracing, and ADK ObservabilityPlugin."""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from google.adk.agents.callback_context import CallbackContext
from google.adk.models import LlmRequest, LlmResponse
from google.adk.plugins import BasePlugin
from google.adk.tools import BaseTool, ToolContext
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import ConsoleSpanExporter, SimpleSpanProcessor


class StructuredJsonFormatter(logging.Formatter):
    """Formats log records as single-line JSON for log aggregation systems."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.now(UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        for key in (
            "event",
            "agent_name",
            "invocation_id",
            "tool_name",
            "latency_ms",
            "prompt_tokens",
            "output_tokens",
            "status",
            "error_type",
        ):
            value = getattr(record, key, None)
            if value is not None:
                payload[key] = value
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str)


def configure_observability(
    log_level: str = "INFO",
    enable_otel_console: bool = False,
) -> tuple[logging.Logger, trace.Tracer]:
    """Configure structured JSON logging and OpenTelemetry tracing."""
    logger = logging.getLogger("acmeops.telemetry")
    logger.setLevel(getattr(logging, log_level.upper(), logging.INFO))
    if not logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(StructuredJsonFormatter())
        logger.addHandler(handler)
        logger.propagate = False

    if enable_otel_console:
        provider = TracerProvider()
        provider.add_span_processor(SimpleSpanProcessor(ConsoleSpanExporter()))
        trace.set_tracer_provider(provider)

    tracer = trace.get_tracer("acmeops")
    return logger, tracer


@dataclass
class TelemetryMetrics:
    """In-memory runtime telemetry counters collected by ObservabilityPlugin."""

    model_calls: int = 0
    tool_calls: int = 0
    tool_errors: int = 0
    policy_blocks: int = 0
    prompt_tokens: int = 0
    output_tokens: int = 0
    tool_latencies_ms: dict[str, list[float]] = field(default_factory=dict)

    def snapshot(self) -> dict[str, Any]:
        """Return a JSON-serializable summary of collected telemetry."""
        avg_latencies = {
            name: round(sum(values) / len(values), 2)
            for name, values in self.tool_latencies_ms.items()
            if values
        }
        return {
            "model_calls": self.model_calls,
            "tool_calls": self.tool_calls,
            "tool_errors": self.tool_errors,
            "policy_blocks": self.policy_blocks,
            "prompt_tokens": self.prompt_tokens,
            "output_tokens": self.output_tokens,
            "avg_tool_latency_ms": avg_latencies,
        }


class ObservabilityPlugin(BasePlugin):
    """ADK global plugin recording OTel spans, token usage, and structured tool telemetry."""

    def __init__(
        self,
        name: str = "acmeops_observability",
        log_level: str = "INFO",
        enable_otel_console: bool = False,
    ) -> None:
        super().__init__(name=name)
        self.logger, self.tracer = configure_observability(
            log_level=log_level,
            enable_otel_console=enable_otel_console,
        )
        self.metrics = TelemetryMetrics()
        self._model_starts: dict[str, float] = {}
        self._tool_starts: dict[str, float] = {}
        self._tool_spans: dict[str, Any] = {}

    @staticmethod
    def _context_key(ctx: Any, suffix: str) -> str:
        invocation_id = getattr(ctx, "invocation_id", "unknown")
        agent_name = getattr(ctx, "agent_name", "unknown")
        return f"{invocation_id}:{agent_name}:{suffix}"

    async def before_model_callback(
        self,
        *,
        callback_context: CallbackContext,
        llm_request: LlmRequest,
    ) -> LlmResponse | None:
        del llm_request
        key = self._context_key(callback_context, "model")
        self._model_starts[key] = time.perf_counter()
        self.logger.info(
            "Model request started",
            extra={
                "event": "model_start",
                "agent_name": getattr(callback_context, "agent_name", "unknown"),
                "invocation_id": getattr(callback_context, "invocation_id", "unknown"),
            },
        )
        return None

    async def after_model_callback(
        self,
        *,
        callback_context: CallbackContext,
        llm_response: LlmResponse,
    ) -> LlmResponse | None:
        key = self._context_key(callback_context, "model")
        started = self._model_starts.pop(key, None)
        latency_ms = round((time.perf_counter() - started) * 1000, 2) if started else 0.0

        self.metrics.model_calls += 1
        usage = getattr(llm_response, "usage_metadata", None)
        prompt_tokens = int(getattr(usage, "prompt_token_count", 0) or 0)
        output_tokens = int(getattr(usage, "candidates_token_count", 0) or 0)
        self.metrics.prompt_tokens += prompt_tokens
        self.metrics.output_tokens += output_tokens

        with self.tracer.start_as_current_span("acmeops.model_call") as span:
            span.set_attribute("acmeops.agent_name", getattr(callback_context, "agent_name", ""))
            span.set_attribute("acmeops.latency_ms", latency_ms)
            span.set_attribute("acmeops.prompt_tokens", prompt_tokens)
            span.set_attribute("acmeops.output_tokens", output_tokens)

        self.logger.info(
            "Model response received",
            extra={
                "event": "model_end",
                "agent_name": getattr(callback_context, "agent_name", "unknown"),
                "invocation_id": getattr(callback_context, "invocation_id", "unknown"),
                "latency_ms": latency_ms,
                "prompt_tokens": prompt_tokens,
                "output_tokens": output_tokens,
            },
        )
        return None

    async def before_tool_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
    ) -> Any:
        key = self._context_key(tool_context, f"tool:{tool.name}")
        self._tool_starts[key] = time.perf_counter()
        span = self.tracer.start_span(f"acmeops.tool.{tool.name}")
        span.set_attribute("acmeops.tool.name", tool.name)
        span.set_attribute("acmeops.tool.arg_keys", ",".join(sorted(tool_args.keys())))
        self._tool_spans[key] = span

        self.logger.info(
            "Tool invocation started",
            extra={
                "event": "tool_start",
                "tool_name": tool.name,
                "agent_name": getattr(tool_context, "agent_name", "unknown"),
                "invocation_id": getattr(tool_context, "invocation_id", "unknown"),
            },
        )
        return None

    async def after_tool_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
        result: Any,
    ) -> Any:
        del tool_args
        key = self._context_key(tool_context, f"tool:{tool.name}")
        started = self._tool_starts.pop(key, None)
        latency_ms = round((time.perf_counter() - started) * 1000, 2) if started else 0.0

        self.metrics.tool_calls += 1
        self.metrics.tool_latencies_ms.setdefault(tool.name, []).append(latency_ms)

        status = result.get("status", "ok") if isinstance(result, dict) else "ok"
        if status == "blocked":
            self.metrics.policy_blocks += 1

        span = self._tool_spans.pop(key, None)
        if span is not None:
            span.set_attribute("acmeops.tool.status", str(status))
            span.set_attribute("acmeops.latency_ms", latency_ms)
            span.end()

        self.logger.info(
            "Tool invocation finished",
            extra={
                "event": "tool_end",
                "tool_name": tool.name,
                "agent_name": getattr(tool_context, "agent_name", "unknown"),
                "invocation_id": getattr(tool_context, "invocation_id", "unknown"),
                "latency_ms": latency_ms,
                "status": str(status),
            },
        )
        return None

    async def on_tool_error_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
        error: Exception,
    ) -> Any:
        del tool_args
        key = self._context_key(tool_context, f"tool:{tool.name}")
        self._tool_starts.pop(key, None)
        self.metrics.tool_errors += 1

        span = self._tool_spans.pop(key, None)
        if span is not None:
            span.record_exception(error)
            span.set_attribute("acmeops.tool.status", "error")
            span.end()

        self.logger.error(
            "Tool invocation raised an exception",
            extra={
                "event": "tool_error",
                "tool_name": tool.name,
                "agent_name": getattr(tool_context, "agent_name", "unknown"),
                "invocation_id": getattr(tool_context, "invocation_id", "unknown"),
                "error_type": type(error).__name__,
            },
        )
        return None

    def get_metrics_snapshot(self) -> dict[str, Any]:
        """Return aggregated runtime metrics for diagnostics and tests."""
        return self.metrics.snapshot()
