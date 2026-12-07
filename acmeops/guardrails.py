"""Deterministic ADK guardrails for remediation safety, secret blocking, and PII scrubbing."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from google.adk.agents.callback_context import CallbackContext
from google.adk.models import LlmRequest, LlmResponse
from google.adk.tools import BaseTool, ToolContext
from google.genai import types
from pydantic import BaseModel

from acmeops.config import DESTRUCTIVE_ACTIONS, VALID_SERVICES
from acmeops.pii_scrubber import LocalPIIScrubber, PIIScrubber
from acmeops.schemas import PolicyBlockResponse

APPROVAL_TOKEN_PATTERN = re.compile(r"^APPROVE-INC-\d{3,}$")

HARD_BLOCK_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("google_api_key", re.compile(r"AIza[0-9A-Za-z_-]{20,}")),
    ("openai_style_key", re.compile(r"sk-[A-Za-z0-9]{20,}")),
    ("github_pat", re.compile(r"(?:github_pat|ghp)_[A-Za-z0-9_]{20,}")),
    ("private_key_block", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
)

SERVICE_SCOPED_TOOLS: frozenset[str] = frozenset(
    {
        "query_service_logs",
        "get_service_metrics",
        "lookup_runbook",
        "search_past_incidents",
        "create_incident_ticket",
        "execute_remediation",
    }
)


def remediation_policy_guardrail(
    tool: BaseTool,
    args: dict[str, Any],
    tool_context: ToolContext,
) -> dict[str, Any] | None:
    """Enforce deterministic safety policies before any agent tool runs.

    1. Blocks hallucinated service names on service-scoped tools.
    2. Blocks live (dry_run=False) destructive remediations unless a valid
       approval token (APPROVE-INC-###) or user state approval flag is present.
    """
    audit_log = list(tool_context.state.get("temp:policy_audit", []))

    if tool.name in SERVICE_SCOPED_TOOLS and "service_name" in args:
        raw_service = str(args["service_name"]).strip().lower()
        args["service_name"] = raw_service
        if raw_service not in VALID_SERVICES:
            decision = {
                "tool": tool.name,
                "decision": "blocked",
                "reason": f"unknown_service:{raw_service}",
            }
            audit_log.append(decision)
            tool_context.state["temp:policy_audit"] = audit_log
            return PolicyBlockResponse(
                policy="permitted_service_inventory",
                reason=(
                    f"Policy guardrail blocked tool '{tool.name}': service '{raw_service}' "
                    f"is not in the permitted AcmeShop inventory ({', '.join(VALID_SERVICES)})."
                ),
                recovery_hint=f"Retry using one of: {', '.join(VALID_SERVICES)}.",
            ).model_dump(mode="json")

    if tool.name == "execute_remediation":
        action = str(args.get("action", "")).strip().lower()
        dry_run = bool(args.get("dry_run", True))
        approval_token = str(args.get("approval_token", "")).strip()
        state_approved = bool(tool_context.state.get("user:remediation_approved", False))

        if action in DESTRUCTIVE_ACTIONS and not dry_run:
            token_valid = bool(APPROVAL_TOKEN_PATTERN.match(approval_token))
            if not (token_valid or state_approved):
                decision = {
                    "tool": tool.name,
                    "action": action,
                    "decision": "blocked",
                    "reason": "missing_approval_for_destructive_live_action",
                }
                audit_log.append(decision)
                tool_context.state["temp:policy_audit"] = audit_log
                return PolicyBlockResponse(
                    policy="human_approval_required",
                    action=action,
                    reason=(
                        "Policy guardrail blocked live execution of destructive action "
                        f"'{action}'. Re-run with dry_run=True to preview impact, or ask the "
                        "on-call engineer for an explicit approval token matching "
                        "'APPROVE-INC-###'."
                    ),
                    recovery_hint="Run with dry_run=True or request an APPROVE-INC-### token.",
                ).model_dump(mode="json")

        audit_log.append(
            {
                "tool": tool.name,
                "action": action,
                "dry_run": dry_run,
                "decision": "allowed",
            }
        )
        tool_context.state["temp:policy_audit"] = audit_log

    return None


def make_pii_and_secret_guardrail(
    scrubber: PIIScrubber | None = None,
) -> Callable[[CallbackContext, LlmRequest], LlmResponse | None]:
    """Create a before_model_callback that blocks raw credentials and actively scrubs PII."""
    active_scrubber = scrubber or LocalPIIScrubber()

    def _callback(
        callback_context: CallbackContext,
        llm_request: LlmRequest,
    ) -> LlmResponse | None:
        total_redactions = 0
        redacted_types: list[str] = []

        for content in llm_request.contents or []:
            for part in content.parts or []:
                text = getattr(part, "text", None)
                if not text:
                    continue
                for pattern_name, regex in HARD_BLOCK_SECRET_PATTERNS:
                    if regex.search(text):
                        return LlmResponse(
                            content=types.Content(
                                role="model",
                                parts=[
                                    types.Part.from_text(
                                        text=(
                                            "Security guardrail triggered: your message appears "
                                            f"to contain a credential or secret ({pattern_name}). "
                                            "Remove sensitive keys and retry with synthetic data."
                                        )
                                    )
                                ],
                            )
                        )

                scrub_res = active_scrubber.scrub_text(text)
                if scrub_res.redactions_count > 0:
                    part.text = scrub_res.text
                    total_redactions += scrub_res.redactions_count
                    for info_type in scrub_res.redacted_types:
                        if info_type not in redacted_types:
                            redacted_types.append(info_type)

        state = getattr(callback_context, "state", None)
        if total_redactions > 0 and state is not None:
            prior = int(state.get("temp:pii_redaction_count", 0) or 0)
            state["temp:pii_redaction_count"] = prior + total_redactions
            state["temp:pii_redacted_types"] = redacted_types

        return None

    return _callback


secret_leak_guardrail = make_pii_and_secret_guardrail()


def make_tool_output_scrubber(
    scrubber: PIIScrubber | None = None,
) -> Callable[[BaseTool, dict[str, Any], ToolContext, Any], dict[str, Any] | None]:
    """Create an after_tool_callback that actively scrubs PII from tool outputs."""
    active_scrubber = scrubber or LocalPIIScrubber()

    def _after_tool_callback(
        tool: BaseTool,
        args: dict[str, Any],
        tool_context: ToolContext,
        tool_response: Any,
    ) -> dict[str, Any] | None:
        del tool, args
        payload = (
            tool_response.model_dump(mode="json")
            if isinstance(tool_response, BaseModel)
            else tool_response
        )
        scrubbed, count, info_types = active_scrubber.scrub_structure(payload)
        if count > 0:
            state = getattr(tool_context, "state", None)
            if state is not None:
                prior = int(state.get("temp:pii_redaction_count", 0) or 0)
                state["temp:pii_redaction_count"] = prior + count
                state["temp:pii_redacted_types"] = info_types
            return scrubbed if isinstance(scrubbed, dict) else {"result": scrubbed}
        return None

    return _after_tool_callback
