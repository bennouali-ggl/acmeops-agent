"""Strictly typed ADK tools with Pydantic schemas and StrEnums for AcmeShop triage."""

from __future__ import annotations

from datetime import UTC, datetime

from google.adk.tools import ToolContext

from acmeops.config import DESTRUCTIVE_ACTIONS
from acmeops.data_store import load_synthetic_dataset
from acmeops.schemas import (
    ActiveIncidentsResponse,
    EngineerPreferencesResponse,
    IncidentSeverity,
    IncidentSummary,
    IncidentTicket,
    IncidentTicketResponse,
    LogEntry,
    LogSeverity,
    PastIncident,
    PastIncidentsResponse,
    PostmortemApprovalResponse,
    PostmortemVerdict,
    RemediationAction,
    RemediationMode,
    RemediationRecord,
    RemediationResponse,
    RiskTier,
    Runbook,
    RunbookResponse,
    ServiceLogsResponse,
    ServiceMetrics,
    ServiceMetricsResponse,
    ServiceName,
    ToolErrorResponse,
    ToolStatus,
    VerbosityLevel,
)


def _parse_service(raw: ServiceName | str) -> ServiceName | ToolErrorResponse:
    try:
        return ServiceName(str(raw).strip().lower())
    except ValueError:
        allowed = [svc.value for svc in ServiceName]
        return ToolErrorResponse(
            error_code="unknown_service",
            message=f"Unknown service '{raw}'. Valid AcmeShop services are: {', '.join(allowed)}.",
            allowed_values=allowed,
            recovery_hint="Retry using one of the allowed ServiceName values.",
        )


def _parse_log_severity(raw: LogSeverity | str) -> LogSeverity | ToolErrorResponse:
    try:
        return LogSeverity(str(raw).strip().upper())
    except ValueError:
        allowed = [lvl.value for lvl in LogSeverity]
        return ToolErrorResponse(
            error_code="invalid_log_severity",
            message=f"Invalid severity '{raw}'. Use one of: {', '.join(allowed)}.",
            allowed_values=allowed,
            recovery_hint="Retry with severity set to ALL, INFO, WARN, or ERROR.",
        )


def _parse_incident_severity(raw: IncidentSeverity | str) -> IncidentSeverity | ToolErrorResponse:
    try:
        return IncidentSeverity(str(raw).strip().upper())
    except ValueError:
        allowed = [sev.value for sev in IncidentSeverity]
        return ToolErrorResponse(
            error_code="invalid_incident_severity",
            message=f"Invalid severity '{raw}'. Use one of: {', '.join(allowed)}.",
            allowed_values=allowed,
            recovery_hint="Retry with severity set to SEV-1, SEV-2, SEV-3, or SEV-4.",
        )


def _parse_verbosity(raw: VerbosityLevel | str) -> VerbosityLevel | ToolErrorResponse:
    try:
        return VerbosityLevel(str(raw).strip().lower())
    except ValueError:
        allowed = [lvl.value for lvl in VerbosityLevel]
        return ToolErrorResponse(
            error_code="invalid_verbosity",
            message=f"Invalid verbosity '{raw}'. Must be 'concise' or 'detailed'.",
            allowed_values=allowed,
            recovery_hint="Retry with verbosity='concise' or verbosity='detailed'.",
        )


def _parse_remediation_action(
    raw: RemediationAction | str,
) -> RemediationAction | ToolErrorResponse:
    try:
        return RemediationAction(str(raw).strip().lower())
    except ValueError:
        allowed = [act.value for act in RemediationAction]
        return ToolErrorResponse(
            error_code="unsupported_remediation_action",
            message=(
                f"Unsupported remediation action '{raw}'. Allowed actions: {', '.join(allowed)}."
            ),
            allowed_values=allowed,
            recovery_hint="Call lookup_runbook or retry with an exact RemediationAction enum.",
        )


def list_active_incidents() -> ActiveIncidentsResponse:
    """List all currently active synthetic incidents in the AcmeShop environment.

    Returns:
        ActiveIncidentsResponse containing the environment name and active incidents.
    """
    data = load_synthetic_dataset()
    incidents = [IncidentSummary.model_validate(item) for item in data["active_incidents"]]
    return ActiveIncidentsResponse(
        environment=data["company"],
        count=len(incidents),
        incidents=incidents,
    )


def query_service_logs(
    service_name: ServiceName,
    severity: LogSeverity = LogSeverity.ALL,
    limit: int = 10,
) -> ServiceLogsResponse | ToolErrorResponse:
    """Fetch recent structured application logs for a synthetic AcmeShop service.

    Args:
        service_name: Target AcmeShop ServiceName enum value.
        severity: Optional LogSeverity filter ('ALL', 'INFO', 'WARN', or 'ERROR').
        limit: Maximum number of log entries to return (1-50).

    Returns:
        ServiceLogsResponse with matching logs, or ToolErrorResponse with recovery guidance.
    """
    service = _parse_service(service_name)
    if isinstance(service, ToolErrorResponse):
        return service

    level = _parse_log_severity(severity)
    if isinstance(level, ToolErrorResponse):
        return level

    clamped_limit = max(1, min(limit, 50))
    data = load_synthetic_dataset()
    raw_entries = data["logs"].get(service.value, [])
    if level != LogSeverity.ALL:
        raw_entries = [entry for entry in raw_entries if entry["severity"] == level.value]

    logs = [LogEntry.model_validate(entry) for entry in raw_entries[:clamped_limit]]
    return ServiceLogsResponse(
        service=service,
        severity_filter=level,
        count=len(logs),
        logs=logs,
    )


def get_service_metrics(
    service_name: ServiceName,
    window_minutes: int = 30,
) -> ServiceMetricsResponse | ToolErrorResponse:
    """Retrieve SLO metrics and anomaly flags for a synthetic AcmeShop service.

    Args:
        service_name: Target AcmeShop ServiceName enum value.
        window_minutes: Lookback window in minutes (5-180).

    Returns:
        ServiceMetricsResponse with SLO status and anomalies, or ToolErrorResponse.
    """
    service = _parse_service(service_name)
    if isinstance(service, ToolErrorResponse):
        return service

    data = load_synthetic_dataset()
    raw_metrics = dict(data["metrics"][service.value])
    raw_metrics["requested_window_minutes"] = max(5, min(window_minutes, 180))
    raw_metrics["slo_breached"] = (
        raw_metrics["error_rate_pct"] > raw_metrics["error_rate_slo_pct"]
        or raw_metrics["p99_latency_ms"] > raw_metrics["p99_slo_ms"]
    )
    return ServiceMetricsResponse(
        service=service,
        metrics=ServiceMetrics.model_validate(raw_metrics),
    )


def lookup_runbook(service_name: ServiceName) -> RunbookResponse | ToolErrorResponse:
    """Look up the operational runbook and permitted remediation actions for a service.

    Args:
        service_name: Target AcmeShop ServiceName enum value.

    Returns:
        RunbookResponse with steps and safe/destructive actions, or ToolErrorResponse.
    """
    service = _parse_service(service_name)
    if isinstance(service, ToolErrorResponse):
        return service

    data = load_synthetic_dataset()
    return RunbookResponse(
        service=service,
        runbook=Runbook.model_validate(data["runbooks"][service.value]),
    )


def search_past_incidents(
    service_name: ServiceName,
) -> PastIncidentsResponse | ToolErrorResponse:
    """Search historical synthetic postmortems for recurring patterns on a service.

    Args:
        service_name: Target AcmeShop ServiceName enum value.

    Returns:
        PastIncidentsResponse listing historical incidents and lessons learned.
    """
    service = _parse_service(service_name)
    if isinstance(service, ToolErrorResponse):
        return service

    data = load_synthetic_dataset()
    matches = [
        PastIncident.model_validate(item)
        for item in data["past_incidents"]
        if item["service"] == service.value
    ]
    return PastIncidentsResponse(
        service=service,
        count=len(matches),
        past_incidents=matches,
    )


def set_engineer_preferences(
    engineer_name: str,
    verbosity: VerbosityLevel = VerbosityLevel.CONCISE,
    tool_context: ToolContext | None = None,
) -> EngineerPreferencesResponse | ToolErrorResponse:
    """Persist on-call engineer profile preferences in user-scoped session state.

    Args:
        engineer_name: Display name of the on-call engineer.
        verbosity: Preferred VerbosityLevel ('concise' or 'detailed').
        tool_context: ADK ToolContext automatically injected by the framework.

    Returns:
        EngineerPreferencesResponse confirming stored preferences, or ToolErrorResponse.
    """
    parsed_verbosity = _parse_verbosity(verbosity)
    if isinstance(parsed_verbosity, ToolErrorResponse):
        return parsed_verbosity

    cleaned_name = engineer_name.strip() or "On-Call Engineer"
    if tool_context is not None:
        tool_context.state["user:oncall_engineer"] = cleaned_name
        tool_context.state["user:preferred_verbosity"] = parsed_verbosity.value

    return EngineerPreferencesResponse(
        engineer_name=cleaned_name,
        verbosity=parsed_verbosity,
        persisted_in_user_state=tool_context is not None,
    )


def create_incident_ticket(
    incident_id: str,
    service_name: ServiceName,
    severity: IncidentSeverity,
    title: str,
    root_cause: str,
    tool_context: ToolContext | None = None,
) -> IncidentTicketResponse | ToolErrorResponse:
    """Create or update a synthetic incident tracking ticket in session state.

    Args:
        incident_id: Incident identifier (e.g., 'INC-101').
        service_name: Impacted AcmeShop ServiceName enum value.
        severity: IncidentSeverity tier ('SEV-1', 'SEV-2', 'SEV-3', or 'SEV-4').
        title: Concise incident title.
        root_cause: Verified root cause summary based on logs and metrics.
        tool_context: ADK ToolContext automatically injected by the framework.

    Returns:
        IncidentTicketResponse with the validated ticket payload, or ToolErrorResponse.
    """
    service = _parse_service(service_name)
    if isinstance(service, ToolErrorResponse):
        return service

    parsed_severity = _parse_incident_severity(severity)
    if isinstance(parsed_severity, ToolErrorResponse):
        return parsed_severity

    ticket = IncidentTicket(
        ticket_id=f"TKT-{incident_id.strip().upper()}",
        incident_id=incident_id.strip().upper(),
        service=service,
        severity=parsed_severity,
        title=title.strip(),
        root_cause=root_cause.strip(),
        created_at=datetime.now(UTC).isoformat(),
    )

    if tool_context is not None:
        tool_context.state["active_ticket"] = ticket.model_dump(mode="json")
        audit_trail = list(tool_context.state.get("temp:audit_trail", []))
        audit_trail.append(f"ticket_created:{ticket.ticket_id}")
        tool_context.state["temp:audit_trail"] = audit_trail

    return IncidentTicketResponse(ticket=ticket)


def execute_remediation(
    service_name: ServiceName,
    action: RemediationAction,
    dry_run: bool = True,
    approval_token: str = "",
    tool_context: ToolContext | None = None,
) -> RemediationResponse | ToolErrorResponse:
    """Simulate executing a remediation action against a synthetic AcmeShop service.

    Destructive live actions (dry_run=False) are additionally enforced by the
    before_tool_callback policy guardrail.

    Args:
        service_name: Target AcmeShop ServiceName enum value.
        action: Exact RemediationAction enum identifier. Safe actions: 'scale_db_pool',
            'disable_feature_flag', 'pause_dead_letter_retries',
            'enable_schema_compat_adapter', 'warm_cache', 'enable_request_coalescing'.
            Destructive actions (require approval token when dry_run=False):
            'rollback_deploy', 'restart_pods', 'purge_dlq', 'flush_cache'.
        dry_run: If True, validates and previews the remediation without mutating state.
        approval_token: Explicit engineer approval token (e.g., 'APPROVE-INC-101')
            required for live destructive actions.
        tool_context: ADK ToolContext automatically injected by the framework.

    Returns:
        RemediationResponse summarizing execution, or ToolErrorResponse on invalid inputs.
    """
    service = _parse_service(service_name)
    if isinstance(service, ToolErrorResponse):
        return service

    parsed_action = _parse_remediation_action(action)
    if isinstance(parsed_action, ToolErrorResponse):
        return parsed_action

    mode = RemediationMode.DRY_RUN if dry_run else RemediationMode.EXECUTED
    risk_tier = (
        RiskTier.DESTRUCTIVE
        if parsed_action.value in DESTRUCTIVE_ACTIONS
        else RiskTier.SAFE
    )
    record = RemediationRecord(
        service=service,
        action=parsed_action,
        mode=mode,
        risk_tier=risk_tier,
        approval_token_provided=bool(approval_token.strip()),
        timestamp=datetime.now(UTC).isoformat(),
        simulated_outcome=(
            f"[DRY-RUN] Verified '{parsed_action.value}' plan for {service.value}; "
            "no live change made."
            if dry_run
            else f"[SIMULATED LIVE] Applied '{parsed_action.value}' on {service.value}; "
            "error rate recovering."
        ),
    )

    if tool_context is not None:
        history = list(tool_context.state.get("remediation_log", []))
        history.append(record.model_dump(mode="json"))
        tool_context.state["remediation_log"] = history

    return RemediationResponse(remediation=record)


def approve_postmortem(
    verdict: PostmortemVerdict,
    checklist_summary: str,
    tool_context: ToolContext | None = None,
) -> PostmortemApprovalResponse:
    """Approve a drafted postmortem and exit the postmortem refinement LoopAgent.

    Call this tool ONLY when all 6 required postmortem sections (Incident Summary,
    Customer Impact, Root Cause, Timeline, Remediation & Guardrails, Action Items)
    are complete and grounded in observed evidence.

    Args:
        verdict: PostmortemVerdict enum ('APPROVED' terminates the refinement loop).
        checklist_summary: Brief verification summary of the 6 rubric items.
        tool_context: ADK ToolContext automatically injected by the framework.

    Returns:
        PostmortemApprovalResponse confirming whether the refinement loop terminated.
    """
    normalized_verdict = str(verdict).strip().upper()
    if normalized_verdict != PostmortemVerdict.APPROVED.value:
        return PostmortemApprovalResponse(
            status=ToolStatus.REJECTED,
            escalated=False,
            message="Loop continues: verdict must be 'APPROVED' to finalize the postmortem.",
        )

    if tool_context is not None:
        tool_context.state["postmortem_approved"] = True
        tool_context.state["postmortem_review_notes"] = checklist_summary.strip()
        if "draft_postmortem" in tool_context.state:
            tool_context.state["final_postmortem"] = tool_context.state["draft_postmortem"]
        tool_context.actions.escalate = True

    return PostmortemApprovalResponse(
        status=ToolStatus.APPROVED,
        escalated=True,
        checklist_summary=checklist_summary.strip(),
    )
