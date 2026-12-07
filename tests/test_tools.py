"""Unit tests for strictly typed AcmeOps Pydantic/Enum incident triage tools."""

from __future__ import annotations

from types import SimpleNamespace

from google.adk.tools import FunctionTool

from acmeops.schemas import (
    ActiveIncidentsResponse,
    EngineerPreferencesResponse,
    IncidentSeverity,
    IncidentTicketResponse,
    LogSeverity,
    PastIncidentsResponse,
    PostmortemApprovalResponse,
    PostmortemVerdict,
    RemediationAction,
    RemediationMode,
    RemediationResponse,
    RunbookResponse,
    ServiceLogsResponse,
    ServiceMetricsResponse,
    ServiceName,
    ToolErrorResponse,
    ToolStatus,
    VerbosityLevel,
)
from acmeops.tools import (
    approve_postmortem,
    create_incident_ticket,
    execute_remediation,
    get_service_metrics,
    list_active_incidents,
    lookup_runbook,
    query_service_logs,
    search_past_incidents,
    set_engineer_preferences,
)


def _fake_tool_context(initial_state: dict | None = None):
    return SimpleNamespace(
        state=dict(initial_state or {}),
        actions=SimpleNamespace(escalate=False),
        agent_name="test_agent",
        invocation_id="inv-test-1",
    )


def test_list_active_incidents_returns_pydantic_response() -> None:
    res = list_active_incidents()
    assert isinstance(res, ActiveIncidentsResponse)
    assert res.status == ToolStatus.OK
    assert res.count == 3
    ids = {inc.incident_id for inc in res.incidents}
    assert ids == {"INC-101", "INC-102", "INC-103"}


def test_query_service_logs_filters_severity_and_returns_guided_errors() -> None:
    err_logs = query_service_logs(ServiceName.CHECKOUT_API, severity=LogSeverity.ERROR)
    assert isinstance(err_logs, ServiceLogsResponse)
    assert err_logs.status == ToolStatus.OK
    assert err_logs.count >= 2
    assert all(item.severity == LogSeverity.ERROR for item in err_logs.logs)

    unknown = query_service_logs("nonexistent-service")  # type: ignore[arg-type]
    assert isinstance(unknown, ToolErrorResponse)
    assert unknown.status == ToolStatus.ERROR
    assert unknown.error_code == "unknown_service"
    assert ServiceName.CHECKOUT_API.value in unknown.allowed_values

    bad_sev = query_service_logs(ServiceName.CHECKOUT_API, severity="FATAL")  # type: ignore[arg-type]
    assert isinstance(bad_sev, ToolErrorResponse)
    assert bad_sev.error_code == "invalid_log_severity"


def test_get_service_metrics_computes_slo_breach() -> None:
    res = get_service_metrics(ServiceName.CHECKOUT_API, window_minutes=30)
    assert isinstance(res, ServiceMetricsResponse)
    assert res.status == ToolStatus.OK
    assert res.metrics.slo_breached is True
    assert res.metrics.db_connection_pool_pct == 100.0


def test_lookup_runbook_and_past_incidents() -> None:
    rb = lookup_runbook(ServiceName.CHECKOUT_API)
    assert isinstance(rb, RunbookResponse)
    assert rb.status == ToolStatus.OK
    assert RemediationAction.ROLLBACK_DEPLOY in rb.runbook.destructive_actions_requiring_approval

    past = search_past_incidents(ServiceName.CHECKOUT_API)
    assert isinstance(past, PastIncidentsResponse)
    assert past.status == ToolStatus.OK
    assert past.count == 1
    assert past.past_incidents[0].incident_id == "INC-089"


def test_set_engineer_preferences_writes_user_scoped_state() -> None:
    ctx = _fake_tool_context()
    res = set_engineer_preferences("Alice", verbosity=VerbosityLevel.DETAILED, tool_context=ctx)
    assert isinstance(res, EngineerPreferencesResponse)
    assert res.status == ToolStatus.OK
    assert ctx.state["user:oncall_engineer"] == "Alice"
    assert ctx.state["user:preferred_verbosity"] == "detailed"

    invalid = set_engineer_preferences("Alice", verbosity="verbose", tool_context=ctx)  # type: ignore[arg-type]
    assert isinstance(invalid, ToolErrorResponse)
    assert invalid.status == ToolStatus.ERROR


def test_create_incident_ticket_updates_session_state() -> None:
    ctx = _fake_tool_context()
    res = create_incident_ticket(
        incident_id="INC-101",
        service_name=ServiceName.CHECKOUT_API,
        severity=IncidentSeverity.SEV_1,
        title="Checkout 503 spike",
        root_cause="Unclosed DB transactions in v2.14.0",
        tool_context=ctx,
    )
    assert isinstance(res, IncidentTicketResponse)
    assert res.status == ToolStatus.OK
    assert res.ticket.ticket_id == "TKT-INC-101"
    assert ctx.state["active_ticket"]["severity"] == "SEV-1"
    assert "ticket_created:TKT-INC-101" in ctx.state["temp:audit_trail"]


def test_execute_remediation_records_history_and_validates_action() -> None:
    ctx = _fake_tool_context()
    res = execute_remediation(
        ServiceName.CHECKOUT_API,
        RemediationAction.ROLLBACK_DEPLOY,
        dry_run=True,
        tool_context=ctx,
    )
    assert isinstance(res, RemediationResponse)
    assert res.status == ToolStatus.OK
    assert res.remediation.mode == RemediationMode.DRY_RUN
    assert len(ctx.state["remediation_log"]) == 1

    bad = execute_remediation(
        ServiceName.CHECKOUT_API,
        "drop_database",  # type: ignore[arg-type]
        dry_run=True,
        tool_context=ctx,
    )
    assert isinstance(bad, ToolErrorResponse)
    assert bad.error_code == "unsupported_remediation_action"
    assert RemediationAction.ROLLBACK_DEPLOY.value in bad.allowed_values


def test_approve_postmortem_escalates_only_when_approved() -> None:
    ctx = _fake_tool_context({"draft_postmortem": "# Postmortem Draft"})

    rejected = approve_postmortem(
        PostmortemVerdict.NEEDS_REVISION,
        "Missing timeline",
        tool_context=ctx,
    )
    assert isinstance(rejected, PostmortemApprovalResponse)
    assert rejected.escalated is False
    assert ctx.actions.escalate is False

    approved = approve_postmortem(
        PostmortemVerdict.APPROVED,
        "All 6 sections verified",
        tool_context=ctx,
    )
    assert approved.escalated is True
    assert ctx.actions.escalate is True
    assert ctx.state["postmortem_approved"] is True
    assert ctx.state["final_postmortem"] == "# Postmortem Draft"


def test_adk_function_tool_exports_strict_enum_json_schema() -> None:
    ft = FunctionTool(execute_remediation)
    decl = ft._get_declaration()
    schema = decl.parameters_json_schema
    assert schema is not None
    defs = schema.get("$defs", {})
    assert "ServiceName" in defs
    assert "checkout-api" in defs["ServiceName"]["enum"]
    assert "RemediationAction" in defs
    assert "rollback_deploy" in defs["RemediationAction"]["enum"]
