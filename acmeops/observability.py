"""Structured JSON logging, OpenTelemetry tracing, active PII scrubbing, and ADK telemetry."""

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
from pydantic import BaseModel

from acmeops.pii_scrubber import LocalPIIScrubber, PIIScrubber


class StructuredJsonFormatter(logging.Formatter):
    """Formats log records as single-line JSON with active PII scrubbing."""

    def __init__(self, pii_scrubber: PIIScrubber | None = None) -> None:
        super().__init__()
        self._scrubber = pii_scrubber or LocalPIIScrubber()

    def format(self, record: logging.LogRecord) -> str:
        msg_scrub = self._scrubber.scrub_text(record.getMessage())
        payload: dict[str, Any] = {
            "timestamp": datetime.now(UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": msg_scrub.text,
        }
        for key in (
            "event",
            "agent_name",
            "model_name",
            "invocation_id",
            "tool_name",
            "latency_ms",
            "prompt_tokens",
            "output_tokens",
            "status",
            "pii_redactions",
            "pii_backend",
            "error_type",
        ):
            value = getattr(record, key, None)
            if value is not None:
                if isinstance(value, str):
                    value = self._scrubber.scrub_text(value).text
                payload[key] = value
        if record.exc_info:
            payload["exception"] = self._scrubber.scrub_text(
                self.formatException(record.exc_info)
            ).text
        return json.dumps(payload, default=str)


def configure_observability(
    log_level: str = "INFO",
    enable_otel_console: bool = False,
    pii_scrubber: PIIScrubber | None = None,
) -> tuple[logging.Logger, trace.Tracer]:
    """Configure structured JSON logging (with active PII scrubbing) and OpenTelemetry tracing."""
    logger = logging.getLogger("acmeops.telemetry")
    logger.setLevel(getattr(logging, log_level.upper(), logging.INFO))
    if not logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(StructuredJsonFormatter(pii_scrubber=pii_scrubber))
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
    pii_redactions: int = 0
    prompt_tokens: int = 0
    output_tokens: int = 0
    pii_scrubber_backend: str = "local_active_scrubber"
    model_calls_by_model: dict[str, int] = field(default_factory=dict)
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
            "model_calls_by_model": dict(self.model_calls_by_model),
            "tool_calls": self.tool_calls,
            "tool_errors": self.tool_errors,
            "policy_blocks": self.policy_blocks,
            "pii_redactions": self.pii_redactions,
            "pii_scrubber_backend": self.pii_scrubber_backend,
            "prompt_tokens": self.prompt_tokens,
            "output_tokens": self.output_tokens,
            "avg_tool_latency_ms": avg_latencies,
        }


class ObservabilityPlugin(BasePlugin):
    """ADK global plugin recording OTel spans, token usage, and PII-scrubbed telemetry."""

    def __init__(
        self,
        name: str = "acmeops_observability",
        log_level: str = "INFO",
        enable_otel_console: bool = False,
        pii_scrubber: PIIScrubber | None = None,
    ) -> None:
        super().__init__(name=name)
        self.pii_scrubber: PIIScrubber = pii_scrubber or LocalPIIScrubber()
        self.logger, self.tracer = configure_observability(
            log_level=log_level,
            enable_otel_console=enable_otel_console,
            pii_scrubber=self.pii_scrubber,
        )
        self.metrics = TelemetryMetrics(pii_scrubber_backend=self.pii_scrubber.backend_name)
        self._model_starts: dict[str, float] = {}
        self._model_names: dict[str, str] = {}
        self._tool_starts: dict[str, float] = {}
        self._tool_spans: dict[str, Any] = {}

    @staticmethod
    def _context_key(ctx: Any, suffix: str) -> str:
        invocation_id = getattr(ctx, "invocation_id", "unknown")
        agent_name = getattr(ctx, "agent_name", "unknown")
        return f"{invocation_id}:{agent_name}:{suffix}"

    @staticmethod
    def _extract_status(result: Any) -> str:
        if isinstance(result, BaseModel):
            val = getattr(result, "status", "ok")
            return str(getattr(val, "value", val))
        if isinstance(result, dict):
            if "status" in result:
                return str(result["status"])
            inner = result.get("result")
            if isinstance(inner, BaseModel):
                val = getattr(inner, "status", "ok")
                return str(getattr(val, "value", val))
            if isinstance(inner, dict) and "status" in inner:
                return str(inner["status"])
        return "ok"

    async def before_model_callback(
        self,
        *,
        callback_context: CallbackContext,
        llm_request: LlmRequest,
    ) -> LlmResponse | None:
        key = self._context_key(callback_context, "model")
        self._model_starts[key] = time.perf_counter()
        model_name = str(getattr(llm_request, "model", None) or "unknown")
        self._model_names[key] = model_name

        # Scrub any PII from outgoing prompt contents before model telemetry/invocation.
        redactions = 0
        for content in getattr(llm_request, "contents", None) or []:
            for part in getattr(content, "parts", None) or []:
                text = getattr(part, "text", None)
                if not text:
                    continue
                scrub_res = self.pii_scrubber.scrub_text(text)
                if scrub_res.redactions_count > 0:
                    redactions += scrub_res.redactions_count
        self.metrics.pii_redactions += redactions

        self.logger.info(
            "Model request started",
            extra={
                "event": "model_start",
                "agent_name": getattr(callback_context, "agent_name", "unknown"),
                "model_name": model_name,
                "invocation_id": getattr(callback_context, "invocation_id", "unknown"),
                "pii_redactions": redactions,
                "pii_backend": self.pii_scrubber.backend_name,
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
        model_name = self._model_names.pop(key, "unknown")
        latency_ms = round((time.perf_counter() - started) * 1000, 2) if started else 0.0

        self.metrics.model_calls += 1
        self.metrics.model_calls_by_model[model_name] = (
            self.metrics.model_calls_by_model.get(model_name, 0) + 1
        )
        usage = getattr(llm_response, "usage_metadata", None)
        prompt_tokens = int(getattr(usage, "prompt_token_count", 0) or 0)
        output_tokens = int(getattr(usage, "candidates_token_count", 0) or 0)
        self.metrics.prompt_tokens += prompt_tokens
        self.metrics.output_tokens += output_tokens

        with self.tracer.start_as_current_span("acmeops.model_call") as span:
            span.set_attribute("acmeops.agent_name", getattr(callback_context, "agent_name", ""))
            span.set_attribute("acmeops.model_name", model_name)
            span.set_attribute("acmeops.latency_ms", latency_ms)
            span.set_attribute("acmeops.prompt_tokens", prompt_tokens)
            span.set_attribute("acmeops.output_tokens", output_tokens)

        self.logger.info(
            "Model response received",
            extra={
                "event": "model_end",
                "agent_name": getattr(callback_context, "agent_name", "unknown"),
                "model_name": model_name,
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

        scrubbed_args, redactions, _ = self.pii_scrubber.scrub_structure(tool_args)
        self.metrics.pii_redactions += redactions

        span = self.tracer.start_span(f"acmeops.tool.{tool.name}")
        span.set_attribute("acmeops.tool.name", tool.name)
        span.set_attribute("acmeops.tool.arg_keys", ",".join(sorted(tool_args.keys())))
        span.set_attribute(
            "acmeops.tool.args_scrubbed",
            json.dumps(scrubbed_args, default=str)[:300],
        )
        span.set_attribute("acmeops.pii.redactions", redactions)
        self._tool_spans[key] = span

        self.logger.info(
            "Tool invocation started",
            extra={
                "event": "tool_start",
                "tool_name": tool.name,
                "agent_name": getattr(tool_context, "agent_name", "unknown"),
                "invocation_id": getattr(tool_context, "invocation_id", "unknown"),
                "pii_redactions": redactions,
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

        status = self._extract_status(result)
        if status == "blocked":
            self.metrics.policy_blocks += 1

        _, redactions, _ = self.pii_scrubber.scrub_structure(result)
        self.metrics.pii_redactions += redactions

        span = self._tool_spans.pop(key, None)
        if span is not None:
            span.set_attribute("acmeops.tool.status", status)
            span.set_attribute("acmeops.latency_ms", latency_ms)
            span.set_attribute("acmeops.pii.redactions", redactions)
            span.end()

        self.logger.info(
            "Tool invocation finished",
            extra={
                "event": "tool_end",
                "tool_name": tool.name,
                "agent_name": getattr(tool_context, "agent_name", "unknown"),
                "invocation_id": getattr(tool_context, "invocation_id", "unknown"),
                "latency_ms": latency_ms,
                "status": status,
                "pii_redactions": redactions,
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

        scrubbed_err = self.pii_scrubber.scrub_text(str(error))
        self.metrics.pii_redactions += scrubbed_err.redactions_count

        span = self._tool_spans.pop(key, None)
        if span is not None:
            span.set_attribute("acmeops.tool.status", "error")
            span.set_attribute("acmeops.error.message_scrubbed", scrubbed_err.text[:300])
            span.end()

        self.logger.error(
            f"Tool invocation raised an exception: {scrubbed_err.text}",
            extra={
                "event": "tool_error",
                "tool_name": tool.name,
                "agent_name": getattr(tool_context, "agent_name", "unknown"),
                "invocation_id": getattr(tool_context, "invocation_id", "unknown"),
                "error_type": type(error).__name__,
                "pii_redactions": scrubbed_err.redactions_count,
            },
        )
        return None

    def get_metrics_snapshot(self) -> dict[str, Any]:
        """Return aggregated runtime metrics for diagnostics and tests."""
        return self.metrics.snapshot()
