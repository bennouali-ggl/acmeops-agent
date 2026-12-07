"""Unit tests for ObservabilityPlugin, PII-scrubbed JSON logging, and model metrics."""

from __future__ import annotations

import json
import logging
from types import SimpleNamespace

import pytest

from acmeops.observability import ObservabilityPlugin, StructuredJsonFormatter
from acmeops.schemas import PostmortemApprovalResponse, ToolStatus


def test_structured_json_formatter_outputs_valid_scrubbed_json() -> None:
    formatter = StructuredJsonFormatter()
    record = logging.LogRecord(
        name="acmeops.telemetry",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="Tool finished for alice@example.com from 10.0.0.5",
        args=(),
        exc_info=None,
    )
    record.event = "tool_end"
    record.tool_name = "query_service_logs"
    record.latency_ms = 12.5

    parsed = json.loads(formatter.format(record))
    assert parsed["event"] == "tool_end"
    assert parsed["tool_name"] == "query_service_logs"
    assert parsed["latency_ms"] == 12.5
    assert "alice@example.com" not in parsed["message"]
    assert "10.0.0.5" not in parsed["message"]
    assert "[REDACTED:EMAIL_ADDRESS]" in parsed["message"]
    assert "[REDACTED:IP_ADDRESS]" in parsed["message"]


@pytest.mark.asyncio
async def test_observability_plugin_tracks_models_tools_blocks_pii_and_errors() -> None:
    plugin = ObservabilityPlugin(name="test_obs", enable_otel_console=False)
    ctx = SimpleNamespace(agent_name="root_cause_synthesizer", invocation_id="inv-obs-1")
    tool = SimpleNamespace(name="execute_remediation")

    await plugin.before_model_callback(
        callback_context=ctx,
        llm_request=SimpleNamespace(model="gemini-3.5-flash", contents=[]),
    )
    llm_resp = SimpleNamespace(
        usage_metadata=SimpleNamespace(prompt_token_count=120, candidates_token_count=45)
    )
    await plugin.after_model_callback(callback_context=ctx, llm_response=llm_resp)

    await plugin.before_tool_callback(
        tool=tool,
        tool_args={"service_name": "checkout-api", "contact": "ops@example.com"},
        tool_context=ctx,
    )
    await plugin.after_tool_callback(
        tool=tool,
        tool_args={"service_name": "checkout-api"},
        tool_context=ctx,
        result={"status": "blocked"},
    )

    await plugin.before_tool_callback(tool=tool, tool_args={}, tool_context=ctx)
    await plugin.after_tool_callback(
        tool=tool,
        tool_args={},
        tool_context=ctx,
        result=PostmortemApprovalResponse(status=ToolStatus.APPROVED, escalated=True),
    )

    await plugin.before_tool_callback(tool=tool, tool_args={}, tool_context=ctx)
    await plugin.on_tool_error_callback(
        tool=tool,
        tool_args={},
        tool_context=ctx,
        error=RuntimeError("synthetic timeout for user bob@example.com"),
    )

    snap = plugin.get_metrics_snapshot()
    assert snap["model_calls"] == 1
    assert snap["model_calls_by_model"]["gemini-3.5-flash"] == 1
    assert snap["prompt_tokens"] == 120
    assert snap["output_tokens"] == 45
    assert snap["tool_calls"] == 2
    assert snap["policy_blocks"] == 1
    assert snap["pii_redactions"] >= 2
    assert snap["tool_errors"] == 1
    assert "execute_remediation" in snap["avg_tool_latency_ms"]
