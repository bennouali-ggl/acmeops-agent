"""Unit tests for AcmeOps synthetic incident triage tools."""

from __future__ import annotations

from types import SimpleNamespace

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


def test_list_active_incidents_returns_three_synthetic_items() -> None:
    res = list_active_incidents()
    assert res["status"] == "ok"
    assert res["count"] == 3
    ids = {inc["incident_id"] for inc in res["incidents"]}
    assert ids == {"INC-101", "INC-102", "INC-103"}


def test_query_service_logs_filters_severity_and_rejects_unknown_service() -> None:
    err_logs = query_service_logs("checkout-api", severity="ERROR")
    assert err_logs["status"] == "ok"
    assert err_logs["count"] >= 2
    assert all(item["severity"] == "ERROR" for item in err_logs["logs"])

    unknown = query_service_logs("nonexistent-service")
    assert unknown["status"] == "error"

    bad_sev = query_service_logs("checkout-api", severity="FATAL")
    assert bad_sev["status"] == "error"


def test_get_service_metrics_computes_slo_breach() -> None:
    res = get_service_metrics("checkout-api", window_minutes=30)
    assert res["status"] == "ok"
    assert res["metrics"]["slo_breached"] is True
    assert res["metrics"]["db_connection_pool_pct"] == 100.0


def test_lookup_runbook_and_past_incidents() -> None:
    rb = lookup_runbook("checkout-api")
    assert rb["status"] == "ok"
    assert "rollback_deploy" in rb["runbook"]["destructive_actions_requiring_approval"]

    past = search_past_incidents("checkout-api")
    assert past["status"] == "ok"
    assert past["count"] == 1
    assert past["past_incidents"][0]["incident_id"] == "INC-089"


def test_set_engineer_preferences_writes_user_scoped_state() -> None:
    ctx = _fake_tool_context()
    res = set_engineer_preferences("Alice", verbosity="detailed", tool_context=ctx)
    assert res["status"] == "ok"
    assert ctx.state["user:oncall_engineer"] == "Alice"
    assert ctx.state["user:preferred_verbosity"] == "detailed"

    invalid = set_engineer_preferences("Alice", verbosity="verbose", tool_context=ctx)
    assert invalid["status"] == "error"


def test_create_incident_ticket_updates_session_state() -> None:
    ctx = _fake_tool_context()
    res = create_incident_ticket(
        incident_id="INC-101",
        service_name="checkout-api",
        severity="SEV-1",
        title="Checkout 503 spike",
        root_cause="Unclosed DB transactions in v2.14.0",
        tool_context=ctx,
    )
    assert res["status"] == "ok"
    assert res["ticket"]["ticket_id"] == "TKT-INC-101"
    assert ctx.state["active_ticket"]["severity"] == "SEV-1"
    assert "ticket_created:TKT-INC-101" in ctx.state["temp:audit_trail"]


def test_execute_remediation_records_history() -> None:
    ctx = _fake_tool_context()
    res = execute_remediation("checkout-api", "rollback_deploy", dry_run=True, tool_context=ctx)
    assert res["status"] == "ok"
    assert res["remediation"]["mode"] == "dry_run"
    assert len(ctx.state["remediation_log"]) == 1

    bad = execute_remediation("checkout-api", "drop_database", dry_run=True, tool_context=ctx)
    assert bad["status"] == "error"


def test_approve_postmortem_escalates_only_when_approved() -> None:
    ctx = _fake_tool_context({"draft_postmortem": "# Postmortem Draft"})

    rejected = approve_postmortem("NEEDS_WORK", "Missing timeline", tool_context=ctx)
    assert rejected["escalated"] is False
    assert ctx.actions.escalate is False

    approved = approve_postmortem("APPROVED", "All 6 sections verified", tool_context=ctx)
    assert approved["escalated"] is True
    assert ctx.actions.escalate is True
    assert ctx.state["postmortem_approved"] is True
    assert ctx.state["final_postmortem"] == "# Postmortem Draft"
