"""Typed ADK tools for synthetic AcmeShop incident triage and remediation."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from google.adk.tools import ToolContext

from acmeops.config import DESTRUCTIVE_ACTIONS, SAFE_ACTIONS, VALID_SERVICES
from acmeops.data_store import load_synthetic_dataset

VALID_SEVERITIES = {"SEV-1", "SEV-2", "SEV-3", "SEV-4"}
VALID_LOG_LEVELS = {"ALL", "INFO", "WARN", "ERROR"}


def _unknown_service_error(service_name: str) -> dict[str, Any]:
    return {
        "status": "error",
        "message": (
            f"Unknown service '{service_name}'. "
            f"Valid AcmeShop services are: {', '.join(VALID_SERVICES)}."
        ),
    }


def list_active_incidents() -> dict[str, Any]:
    """List all currently active synthetic incidents in the AcmeShop environment.

    Returns:
        Dictionary containing the environment name and active incident summaries.
    """
    data = load_synthetic_dataset()
    return {
        "status": "ok",
        "environment": data["company"],
        "count": len(data["active_incidents"]),
        "incidents": data["active_incidents"],
    }


def query_service_logs(
    service_name: str,
    severity: str = "ALL",
    limit: int = 10,
) -> dict[str, Any]:
    """Fetch recent structured application logs for a synthetic AcmeShop service.

    Args:
        service_name: Target service name (e.g., 'checkout-api', 'inventory-worker',
            'search-gateway').
        severity: Optional severity filter: 'ALL', 'INFO', 'WARN', or 'ERROR'.
        limit: Maximum number of log entries to return (1-50).

    Returns:
        Dictionary with matching log entries or a structured error message.
    """
    normalized_service = service_name.strip().lower()
    if normalized_service not in VALID_SERVICES:
        return _unknown_service_error(service_name)

    normalized_severity = severity.strip().upper()
    if normalized_severity not in VALID_LOG_LEVELS:
        return {
            "status": "error",
            "message": (
                f"Invalid severity '{severity}'. Use one of: {', '.join(sorted(VALID_LOG_LEVELS))}."
            ),
        }

    clamped_limit = max(1, min(limit, 50))
    data = load_synthetic_dataset()
    entries = data["logs"].get(normalized_service, [])
    if normalized_severity != "ALL":
        entries = [entry for entry in entries if entry["severity"] == normalized_severity]

    return {
        "status": "ok",
        "service": normalized_service,
        "severity_filter": normalized_severity,
        "count": len(entries[:clamped_limit]),
        "logs": entries[:clamped_limit],
    }


def get_service_metrics(service_name: str, window_minutes: int = 30) -> dict[str, Any]:
    """Retrieve SLO metrics and anomaly flags for a synthetic AcmeShop service.

    Args:
        service_name: Target service name (e.g., 'checkout-api').
        window_minutes: Lookback window in minutes (5-180).

    Returns:
        Dictionary with latency, error rate, resource saturation, and anomalies.
    """
    normalized_service = service_name.strip().lower()
    if normalized_service not in VALID_SERVICES:
        return _unknown_service_error(service_name)

    data = load_synthetic_dataset()
    metrics = dict(data["metrics"][normalized_service])
    metrics["requested_window_minutes"] = max(5, min(window_minutes, 180))
    metrics["slo_breached"] = (
        metrics["error_rate_pct"] > metrics["error_rate_slo_pct"]
        or metrics["p99_latency_ms"] > metrics["p99_slo_ms"]
    )
    return {
        "status": "ok",
        "service": normalized_service,
        "metrics": metrics,
    }


def lookup_runbook(service_name: str) -> dict[str, Any]:
    """Look up the operational runbook and permitted remediation actions for a service.

    Args:
        service_name: Target service name (e.g., 'checkout-api').

    Returns:
        Dictionary containing runbook steps, safe actions, and actions requiring approval.
    """
    normalized_service = service_name.strip().lower()
    if normalized_service not in VALID_SERVICES:
        return _unknown_service_error(service_name)

    data = load_synthetic_dataset()
    return {
        "status": "ok",
        "service": normalized_service,
        "runbook": data["runbooks"][normalized_service],
    }


def search_past_incidents(service_name: str) -> dict[str, Any]:
    """Search historical synthetic postmortems for recurring patterns on a service.

    Args:
        service_name: Target service name (e.g., 'checkout-api').

    Returns:
        Dictionary listing historical incidents, root causes, and lessons learned.
    """
    normalized_service = service_name.strip().lower()
    if normalized_service not in VALID_SERVICES:
        return _unknown_service_error(service_name)

    data = load_synthetic_dataset()
    matches = [
        item for item in data["past_incidents"] if item["service"] == normalized_service
    ]
    return {
        "status": "ok",
        "service": normalized_service,
        "count": len(matches),
        "past_incidents": matches,
    }


def set_engineer_preferences(
    engineer_name: str,
    verbosity: str = "concise",
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Persist on-call engineer profile preferences in user-scoped session state.

    Args:
        engineer_name: Display name of the on-call engineer.
        verbosity: Preferred output detail level ('concise' or 'detailed').
        tool_context: ADK ToolContext automatically injected by the framework.

    Returns:
        Confirmation dictionary with stored preference values.
    """
    normalized_verbosity = verbosity.strip().lower()
    if normalized_verbosity not in {"concise", "detailed"}:
        return {
            "status": "error",
            "message": "verbosity must be either 'concise' or 'detailed'.",
        }

    cleaned_name = engineer_name.strip() or "On-Call Engineer"
    if tool_context is not None:
        tool_context.state["user:oncall_engineer"] = cleaned_name
        tool_context.state["user:preferred_verbosity"] = normalized_verbosity

    return {
        "status": "ok",
        "engineer_name": cleaned_name,
        "verbosity": normalized_verbosity,
        "persisted_in_user_state": tool_context is not None,
    }


def create_incident_ticket(
    incident_id: str,
    service_name: str,
    severity: str,
    title: str,
    root_cause: str,
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Create or update a synthetic incident tracking ticket in session state.

    Args:
        incident_id: Incident identifier (e.g., 'INC-101').
        service_name: Impacted AcmeShop service name.
        severity: Incident severity ('SEV-1', 'SEV-2', 'SEV-3', or 'SEV-4').
        title: Concise incident title.
        root_cause: Verified root cause summary based on logs and metrics.
        tool_context: ADK ToolContext automatically injected by the framework.

    Returns:
        Structured ticket payload confirming creation.
    """
    normalized_service = service_name.strip().lower()
    if normalized_service not in VALID_SERVICES:
        return _unknown_service_error(service_name)

    normalized_severity = severity.strip().upper()
    if normalized_severity not in VALID_SEVERITIES:
        return {
            "status": "error",
            "message": f"Invalid severity '{severity}'. Use one of: SEV-1, SEV-2, SEV-3, SEV-4.",
        }

    ticket = {
        "ticket_id": f"TKT-{incident_id.strip().upper()}",
        "incident_id": incident_id.strip().upper(),
        "service": normalized_service,
        "severity": normalized_severity,
        "title": title.strip(),
        "root_cause": root_cause.strip(),
        "created_at": datetime.now(UTC).isoformat(),
        "status": "open",
    }

    if tool_context is not None:
        tool_context.state["active_ticket"] = ticket
        audit_trail = list(tool_context.state.get("temp:audit_trail", []))
        audit_trail.append(f"ticket_created:{ticket['ticket_id']}")
        tool_context.state["temp:audit_trail"] = audit_trail

    return {"status": "ok", "ticket": ticket}


def execute_remediation(
    service_name: str,
    action: str,
    dry_run: bool = True,
    approval_token: str = "",
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Simulate executing a remediation action against a synthetic AcmeShop service.

    Destructive live actions (dry_run=False) are additionally enforced by the
    before_tool_callback policy guardrail.

    Args:
        service_name: Target service name ('checkout-api', 'inventory-worker',
            or 'search-gateway').
        action: Exact runbook action identifier. Safe actions: 'scale_db_pool',
            'disable_feature_flag', 'pause_dead_letter_retries',
            'enable_schema_compat_adapter', 'warm_cache', 'enable_request_coalescing'.
            Destructive actions (require approval token when dry_run=False):
            'rollback_deploy', 'restart_pods', 'purge_dlq', 'flush_cache'.
        dry_run: If True, validates and previews the remediation without mutating state.
        approval_token: Explicit engineer approval token (e.g., 'APPROVE-INC-101')
            required for live destructive actions.
        tool_context: ADK ToolContext automatically injected by the framework.

    Returns:
        Structured remediation execution summary.
    """
    normalized_service = service_name.strip().lower()
    if normalized_service not in VALID_SERVICES:
        return _unknown_service_error(service_name)

    normalized_action = action.strip().lower()
    all_actions = SAFE_ACTIONS | DESTRUCTIVE_ACTIONS
    if normalized_action not in all_actions:
        return {
            "status": "error",
            "message": (
                f"Unsupported remediation action '{action}'. "
                f"Allowed actions: {', '.join(sorted(all_actions))}."
            ),
        }

    mode = "dry_run" if dry_run else "executed"
    record = {
        "service": normalized_service,
        "action": normalized_action,
        "mode": mode,
        "risk_tier": "destructive" if normalized_action in DESTRUCTIVE_ACTIONS else "safe",
        "approval_token_provided": bool(approval_token.strip()),
        "timestamp": datetime.now(UTC).isoformat(),
        "simulated_outcome": (
            f"[DRY-RUN] Verified '{normalized_action}' plan for {normalized_service}; "
            "no live change made."
            if dry_run
            else f"[SIMULATED LIVE] Applied '{normalized_action}' on {normalized_service}; "
            "error rate recovering."
        ),
    }

    if tool_context is not None:
        history = list(tool_context.state.get("remediation_log", []))
        history.append(record)
        tool_context.state["remediation_log"] = history

    return {"status": "ok", "remediation": record}


def approve_postmortem(
    verdict: str,
    checklist_summary: str,
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Approve a drafted postmortem and exit the postmortem refinement LoopAgent.

    Call this tool ONLY when all 6 required postmortem sections (Incident Summary,
    Customer Impact, Root Cause, Timeline, Remediation & Guardrails, Action Items)
    are complete and grounded in observed evidence.

    Args:
        verdict: Must be 'APPROVED' to terminate the refinement loop.
        checklist_summary: Brief verification summary of the 6 rubric items.
        tool_context: ADK ToolContext automatically injected by the framework.

    Returns:
        Status dict confirming whether the refinement loop has terminated.
    """
    if verdict.strip().upper() != "APPROVED":
        return {
            "status": "rejected",
            "escalated": False,
            "message": "Loop continues: verdict must be 'APPROVED' to finalize the postmortem.",
        }

    if tool_context is not None:
        tool_context.state["postmortem_approved"] = True
        tool_context.state["postmortem_review_notes"] = checklist_summary.strip()
        if "draft_postmortem" in tool_context.state:
            tool_context.state["final_postmortem"] = tool_context.state["draft_postmortem"]
        tool_context.actions.escalate = True

    return {
        "status": "approved",
        "escalated": True,
        "checklist_summary": checklist_summary.strip(),
    }
