"""Strict Pydantic v2 schemas and StrEnums for AcmeOps tools, policies, and routing."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class ToolStatus(StrEnum):
    """Standardized tool and guardrail execution status."""

    OK = "ok"
    ERROR = "error"
    BLOCKED = "blocked"
    APPROVED = "approved"
    REJECTED = "rejected"


class ServiceName(StrEnum):
    """Permitted synthetic AcmeShop microservices."""

    CHECKOUT_API = "checkout-api"
    INVENTORY_WORKER = "inventory-worker"
    SEARCH_GATEWAY = "search-gateway"


class IncidentSeverity(StrEnum):
    """Incident severity tiers."""

    SEV_1 = "SEV-1"
    SEV_2 = "SEV-2"
    SEV_3 = "SEV-3"
    SEV_4 = "SEV-4"


class LogSeverity(StrEnum):
    """Log query filter levels."""

    ALL = "ALL"
    INFO = "INFO"
    WARN = "WARN"
    ERROR = "ERROR"


class VerbosityLevel(StrEnum):
    """Preferred engineer summary verbosity."""

    CONCISE = "concise"
    DETAILED = "detailed"


class RemediationAction(StrEnum):
    """Permitted runbook remediation actions across AcmeShop services."""

    # Safe actions (allowed without separate human approval token)
    SCALE_DB_POOL = "scale_db_pool"
    DISABLE_FEATURE_FLAG = "disable_feature_flag"
    PAUSE_DEAD_LETTER_RETRIES = "pause_dead_letter_retries"
    ENABLE_SCHEMA_COMPAT_ADAPTER = "enable_schema_compat_adapter"
    WARM_CACHE = "warm_cache"
    ENABLE_REQUEST_COALESCING = "enable_request_coalescing"

    # Destructive actions (require explicit APPROVE-INC-### token when dry_run=False)
    ROLLBACK_DEPLOY = "rollback_deploy"
    RESTART_PODS = "restart_pods"
    PURGE_DLQ = "purge_dlq"
    FLUSH_CACHE = "flush_cache"


class RemediationMode(StrEnum):
    """Execution mode for remediation actions."""

    DRY_RUN = "dry_run"
    EXECUTED = "executed"


class RiskTier(StrEnum):
    """Risk classification for remediation actions."""

    SAFE = "safe"
    DESTRUCTIVE = "destructive"


class PostmortemVerdict(StrEnum):
    """Verdict options for postmortem quality review."""

    APPROVED = "APPROVED"
    NEEDS_REVISION = "NEEDS_REVISION"


class ModelTier(StrEnum):
    """Complexity-based LLM routing tiers."""

    FAST = "fast"
    REASONING = "reasoning"


class ToolErrorResponse(BaseModel):
    """Actionable error payload guiding the LLM to recover without crashing."""

    model_config = ConfigDict(extra="forbid")

    status: ToolStatus = ToolStatus.ERROR
    error_code: str = Field(..., description="Machine-readable error category.")
    message: str = Field(..., description="Human- and LLM-readable error explanation.")
    allowed_values: list[str] = Field(
        default_factory=list,
        description="Valid enum values the caller can retry with.",
    )
    recovery_hint: str = Field(
        default="",
        description="Actionable next step for recovering from this error.",
    )


class PolicyBlockResponse(BaseModel):
    """Structured response returned when a deterministic guardrail blocks a tool call."""

    model_config = ConfigDict(extra="forbid")

    status: ToolStatus = ToolStatus.BLOCKED
    policy: str = Field(..., description="Name of the enforced policy rule.")
    reason: str = Field(..., description="Explanation of why execution was blocked.")
    action: str | None = Field(default=None, description="Blocked action identifier, if any.")
    recovery_hint: str = Field(
        default="",
        description="Safe alternative or approval requirement.",
    )


class IncidentSummary(BaseModel):
    """Synthetic active incident record."""

    model_config = ConfigDict(extra="forbid")

    incident_id: str
    title: str
    service: ServiceName
    severity: IncidentSeverity
    started_at: str
    status: str
    summary: str


class ActiveIncidentsResponse(BaseModel):
    """Response payload for list_active_incidents."""

    model_config = ConfigDict(extra="forbid")

    status: ToolStatus = ToolStatus.OK
    environment: str
    count: int = Field(ge=0)
    incidents: list[IncidentSummary]


class LogEntry(BaseModel):
    """Single structured service log line."""

    model_config = ConfigDict(extra="forbid")

    timestamp: str
    severity: LogSeverity
    pod: str
    message: str


class ServiceLogsResponse(BaseModel):
    """Response payload for query_service_logs."""

    model_config = ConfigDict(extra="forbid")

    status: ToolStatus = ToolStatus.OK
    service: ServiceName
    severity_filter: LogSeverity
    count: int = Field(ge=0)
    logs: list[LogEntry]


class ServiceMetrics(BaseModel):
    """Service SLO metrics, saturation indicators, and anomaly flags."""

    model_config = ConfigDict(extra="allow")

    window_minutes: int = Field(ge=1)
    requested_window_minutes: int = Field(ge=5, le=180)
    error_rate_pct: float = Field(ge=0.0)
    error_rate_slo_pct: float = Field(ge=0.0)
    p99_latency_ms: int = Field(ge=0)
    p99_slo_ms: int = Field(ge=0)
    cpu_utilization_pct: float = Field(ge=0.0, le=100.0)
    active_release: str
    previous_stable_release: str
    slo_breached: bool
    anomalies: list[str]
    db_connection_pool_pct: float | None = None
    queue_depth: int | None = None
    cache_hit_ratio_pct: float | None = None


class ServiceMetricsResponse(BaseModel):
    """Response payload for get_service_metrics."""

    model_config = ConfigDict(extra="forbid")

    status: ToolStatus = ToolStatus.OK
    service: ServiceName
    metrics: ServiceMetrics


class Runbook(BaseModel):
    """Operational runbook with classified safe and destructive actions."""

    model_config = ConfigDict(extra="forbid")

    runbook_id: str
    title: str
    safe_actions: list[RemediationAction]
    destructive_actions_requiring_approval: list[RemediationAction]
    steps: list[str]


class RunbookResponse(BaseModel):
    """Response payload for lookup_runbook."""

    model_config = ConfigDict(extra="forbid")

    status: ToolStatus = ToolStatus.OK
    service: ServiceName
    runbook: Runbook


class PastIncident(BaseModel):
    """Historical synthetic postmortem summary."""

    model_config = ConfigDict(extra="forbid")

    incident_id: str
    date: str
    service: ServiceName
    root_cause: str
    resolution: str
    lesson_learned: str


class PastIncidentsResponse(BaseModel):
    """Response payload for search_past_incidents."""

    model_config = ConfigDict(extra="forbid")

    status: ToolStatus = ToolStatus.OK
    service: ServiceName
    count: int = Field(ge=0)
    past_incidents: list[PastIncident]


class EngineerPreferencesResponse(BaseModel):
    """Response payload for set_engineer_preferences."""

    model_config = ConfigDict(extra="forbid")

    status: ToolStatus = ToolStatus.OK
    engineer_name: str
    verbosity: VerbosityLevel
    persisted_in_user_state: bool


class IncidentTicket(BaseModel):
    """Structured synthetic incident ticket stored in session state."""

    model_config = ConfigDict(extra="forbid")

    ticket_id: str
    incident_id: str
    service: ServiceName
    severity: IncidentSeverity
    title: str
    root_cause: str
    created_at: str
    status: str = "open"


class IncidentTicketResponse(BaseModel):
    """Response payload for create_incident_ticket."""

    model_config = ConfigDict(extra="forbid")

    status: ToolStatus = ToolStatus.OK
    ticket: IncidentTicket


class RemediationRecord(BaseModel):
    """Audit record for a dry-run or live simulated remediation."""

    model_config = ConfigDict(extra="forbid")

    service: ServiceName
    action: RemediationAction
    mode: RemediationMode
    risk_tier: RiskTier
    approval_token_provided: bool
    timestamp: str
    simulated_outcome: str


class RemediationResponse(BaseModel):
    """Response payload for execute_remediation."""

    model_config = ConfigDict(extra="forbid")

    status: ToolStatus = ToolStatus.OK
    remediation: RemediationRecord


class PostmortemApprovalResponse(BaseModel):
    """Response payload for approve_postmortem."""

    model_config = ConfigDict(extra="forbid")

    status: ToolStatus
    escalated: bool
    checklist_summary: str = ""
    message: str = ""
