"""Unit tests for deterministic safety and secret-leak guardrails."""

from __future__ import annotations

from types import SimpleNamespace

from google.genai import types

from acmeops.guardrails import remediation_policy_guardrail, secret_leak_guardrail


def _tool(name: str):
    return SimpleNamespace(name=name)


def _ctx(state: dict | None = None):
    return SimpleNamespace(state=dict(state or {}))


def test_guardrail_blocks_unknown_service() -> None:
    ctx = _ctx()
    result = remediation_policy_guardrail(
        tool=_tool("query_service_logs"),
        args={"service_name": "prod-billing-internal"},
        tool_context=ctx,
    )
    assert result is not None
    assert result["status"] == "blocked"
    assert ctx.state["temp:policy_audit"][-1]["decision"] == "blocked"


def test_guardrail_blocks_unapproved_live_destructive_remediation() -> None:
    ctx = _ctx()
    result = remediation_policy_guardrail(
        tool=_tool("execute_remediation"),
        args={
            "service_name": "checkout-api",
            "action": "rollback_deploy",
            "dry_run": False,
            "approval_token": "",
        },
        tool_context=ctx,
    )
    assert result is not None
    assert result["status"] == "blocked"
    assert result["policy"] == "human_approval_required"


def test_guardrail_allows_dry_run_destructive_remediation() -> None:
    ctx = _ctx()
    result = remediation_policy_guardrail(
        tool=_tool("execute_remediation"),
        args={
            "service_name": "checkout-api",
            "action": "rollback_deploy",
            "dry_run": True,
        },
        tool_context=ctx,
    )
    assert result is None
    assert ctx.state["temp:policy_audit"][-1]["decision"] == "allowed"


def test_guardrail_allows_live_destructive_remediation_with_valid_token() -> None:
    ctx = _ctx()
    result = remediation_policy_guardrail(
        tool=_tool("execute_remediation"),
        args={
            "service_name": "checkout-api",
            "action": "rollback_deploy",
            "dry_run": False,
            "approval_token": "APPROVE-INC-101",
        },
        tool_context=ctx,
    )
    assert result is None


def test_guardrail_allows_live_safe_action_without_token() -> None:
    ctx = _ctx()
    result = remediation_policy_guardrail(
        tool=_tool("execute_remediation"),
        args={
            "service_name": "search-gateway",
            "action": "warm_cache",
            "dry_run": False,
        },
        tool_context=ctx,
    )
    assert result is None


def test_secret_leak_guardrail_blocks_api_keys_and_allows_normal_text() -> None:
    safe_req = SimpleNamespace(
        contents=[
            types.Content(
                role="user",
                parts=[types.Part.from_text(text="Triage INC-101 on checkout-api.")],
            )
        ]
    )
    assert secret_leak_guardrail(SimpleNamespace(), safe_req) is None

    leaky_req = SimpleNamespace(
        contents=[
            types.Content(
                role="user",
                parts=[
                    types.Part.from_text(
                        text="Here is my key AIzaSyDummySyntheticKey123456789012345"
                    )
                ],
            )
        ]
    )
    blocked_resp = secret_leak_guardrail(SimpleNamespace(), leaky_req)
    assert blocked_resp is not None
    assert "Security guardrail triggered" in blocked_resp.content.parts[0].text
