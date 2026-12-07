"""Unit tests for ObservabilityPlugin and structured JSON logging."""

from __future__ import annotations

import json
import logging
from types import SimpleNamespace

import pytest

from acmeops.observability import ObservabilityPlugin, StructuredJsonFormatter


def test_structured_json_formatter_outputs_valid_json() -> None:
    formatter = StructuredJsonFormatter()
    record = logging.LogRecord(
        name="acmeops.telemetry",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="Tool invocation finished",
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


@pytest.mark.asyncio
async def test_observability_plugin_tracks_models_tools_blocks_and_errors() -> None:
    plugin = ObservabilityPlugin(name="test_obs", enable_otel_console=False)
    ctx = SimpleNamespace(agent_name="root_cause_synthesizer", invocation_id="inv-obs-1")
    tool = SimpleNamespace(name="execute_remediation")

    await plugin.before_model_callback(callback_context=ctx, llm_request=SimpleNamespace())
    llm_resp = SimpleNamespace(
        usage_metadata=SimpleNamespace(prompt_token_count=120, candidates_token_count=45)
    )
    await plugin.after_model_callback(callback_context=ctx, llm_response=llm_resp)

    await plugin.before_tool_callback(
        tool=tool, tool_args={"service_name": "checkout-api"}, tool_context=ctx
    )
    await plugin.after_tool_callback(
        tool=tool,
        tool_args={"service_name": "checkout-api"},
        tool_context=ctx,
        result={"status": "blocked"},
    )

    await plugin.before_tool_callback(tool=tool, tool_args={}, tool_context=ctx)
    await plugin.on_tool_error_callback(
        tool=tool,
        tool_args={},
        tool_context=ctx,
        error=RuntimeError("synthetic timeout"),
    )

    snap = plugin.get_metrics_snapshot()
    assert snap["model_calls"] == 1
    assert snap["prompt_tokens"] == 120
    assert snap["output_tokens"] == 45
    assert snap["tool_calls"] == 1
    assert snap["policy_blocks"] == 1
    assert snap["tool_errors"] == 1
    assert "execute_remediation" in snap["avg_tool_latency_ms"]
