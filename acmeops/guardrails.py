"""Deterministic ADK guardrails for remediation safety and secret-leak protection."""

from __future__ import annotations

import re
from typing import Any

from google.adk.agents.callback_context import CallbackContext
from google.adk.models import LlmRequest, LlmResponse
from google.adk.tools import BaseTool, ToolContext
from google.genai import types

from acmeops.config import DESTRUCTIVE_ACTIONS, VALID_SERVICES

APPROVAL_TOKEN_PATTERN = re.compile(r"^APPROVE-INC-\d{3,}$")

SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("google_api_key", re.compile(r"AIza[0-9A-Za-z_-]{20,}")),
    ("openai_style_key", re.compile(r"sk-[A-Za-z0-9]{20,}")),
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
            return {
                "status": "blocked",
                "reason": (
                    f"Policy guardrail blocked tool '{tool.name}': service '{raw_service}' "
                    f"is not in the permitted AcmeShop inventory ({', '.join(VALID_SERVICES)})."
                ),
            }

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
                return {
                    "status": "blocked",
                    "policy": "human_approval_required",
                    "action": action,
                    "reason": (
                        "Policy guardrail blocked live execution of destructive action "
                        f"'{action}'. Re-run with dry_run=True to preview impact, or ask the "
                        "on-call engineer for an explicit approval token matching "
                        "'APPROVE-INC-###'."
                    ),
                }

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


def secret_leak_guardrail(
    callback_context: CallbackContext,
    llm_request: LlmRequest,
) -> LlmResponse | None:
    """Prevent accidental API keys or private keys from being sent to the LLM."""
    del callback_context  # Unused, kept for exact ADK callback signature.

    for content in llm_request.contents or []:
        for part in content.parts or []:
            text = getattr(part, "text", None)
            if not text:
                continue
            for pattern_name, regex in SECRET_PATTERNS:
                if regex.search(text):
                    return LlmResponse(
                        content=types.Content(
                            role="model",
                            parts=[
                                types.Part.from_text(
                                    text=(
                                        "Security guardrail triggered: your message appears to "
                                        f"contain a credential or secret ({pattern_name}). "
                                        "Remove sensitive keys and retry with synthetic data."
                                    )
                                )
                            ],
                        )
                    )
    return None
