"""Multi-agent orchestration graph with complexity-based model routing and ADK App."""

from __future__ import annotations

from google.adk.agents import LlmAgent, LoopAgent, ParallelAgent, SequentialAgent
from google.adk.agents.context_cache_config import ContextCacheConfig
from google.adk.apps import App
from google.adk.apps.app import EventsCompactionConfig
from google.adk.plugins import BasePlugin
from google.adk.plugins.logging_plugin import LoggingPlugin
from google.adk.tools import load_memory, preload_memory

from acmeops.config import Settings, get_settings
from acmeops.guardrails import (
    make_pii_and_secret_guardrail,
    make_tool_output_scrubber,
    remediation_policy_guardrail,
)
from acmeops.memory import MemoryPersistencePlugin, auto_save_session_to_memory
from acmeops.observability import ObservabilityPlugin
from acmeops.pii_scrubber import build_pii_scrubber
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


def build_agent_system(
    settings: Settings | None = None,
) -> tuple[LlmAgent, App, ObservabilityPlugin]:
    """Construct the AcmeOps multi-agent graph, ADK App, and observability plugin.

    Uses strategic complexity-based model routing:
    - Fast tier (Settings.fast_model): coordinator routing and parallel retrieval scouts.
    - Reasoning tier (Settings.reasoning_model): root-cause synthesis, postmortem
      authoring, and rubric-based quality critique.
    """
    cfg = settings or get_settings()
    pii_scrubber = build_pii_scrubber(cfg)
    pii_model_guardrail = make_pii_and_secret_guardrail(pii_scrubber)
    tool_output_scrubber = make_tool_output_scrubber(pii_scrubber)

    # --- Phase 1: Parallel Investigation Scouts (FAST tier) ---
    log_analyst = LlmAgent(
        name="log_analyst",
        model=cfg.model_for_agent("log_analyst"),
        description="Queries structured service logs to isolate error messages and timelines.",
        instruction=(
            "You are the AcmeShop Log Analyst. Identify the impacted service from the user's "
            "request (valid services: checkout-api, inventory-worker, search-gateway). "
            "Call `query_service_logs` for that service with severity='ALL' to capture context "
            "and error timelines. Summarize key timestamps, pods, error types, and release clues "
            "in concise bullet points."
        ),
        tools=[query_service_logs],
        before_tool_callback=remediation_policy_guardrail,
        after_tool_callback=tool_output_scrubber,
        output_key="log_findings",
    )

    metrics_analyst = LlmAgent(
        name="metrics_analyst",
        model=cfg.model_for_agent("metrics_analyst"),
        description="Inspects service SLO metrics, error rates, latency, and saturation.",
        instruction=(
            "You are the AcmeShop Metrics Analyst. Identify the impacted service from the user's "
            "request and call `get_service_metrics`. Report error rate vs SLO, p99 latency vs SLO, "
            "resource saturation, active vs previous stable release, and anomaly highlights."
        ),
        tools=[get_service_metrics],
        before_tool_callback=remediation_policy_guardrail,
        after_tool_callback=tool_output_scrubber,
        output_key="metric_anomalies",
    )

    runbook_researcher = LlmAgent(
        name="runbook_researcher",
        model=cfg.model_for_agent("runbook_researcher"),
        description="Fetches service runbooks and historical incidents to guide safe mitigation.",
        instruction=(
            "You are the AcmeShop Runbook & History Researcher. Identify the impacted service "
            "and call BOTH `lookup_runbook` and `search_past_incidents`. Summarize recommended "
            "mitigation steps, safe actions vs destructive actions requiring approval, and any "
            "matching historical lessons learned."
        ),
        tools=[lookup_runbook, search_past_incidents],
        before_tool_callback=remediation_policy_guardrail,
        after_tool_callback=tool_output_scrubber,
        output_key="runbook_guidance",
    )

    parallel_investigation = ParallelAgent(
        name="parallel_investigation",
        description="Runs log, metrics, and runbook investigation agents concurrently.",
        sub_agents=[log_analyst, metrics_analyst, runbook_researcher],
    )

    # --- Phase 2: Root Cause Synthesis & Guarded Remediation (REASONING tier) ---
    root_cause_synthesizer = LlmAgent(
        name="root_cause_synthesizer",
        model=cfg.model_for_agent("root_cause_synthesizer"),
        description=(
            "Correlates parallel investigation outputs, opens a ticket, and dry-runs mitigation."
        ),
        instruction=(
            "You are the AcmeShop Root Cause Synthesizer.\n\n"
            "Correlate the parallel investigation findings below:\n"
            "- Log Findings:\n{log_findings?}\n\n"
            "- Metric Anomalies:\n{metric_anomalies?}\n\n"
            "- Runbook & Past Incident Guidance:\n{runbook_guidance?}\n\n"
            "Steps:\n"
            "1. Determine the concrete root cause and incident severity.\n"
            "2. Call `create_incident_ticket` with the incident ID (infer INC-101/102/103 or use "
            "INC-999 if unspecified), service name, severity, title, and root cause.\n"
            "3. Call `execute_remediation` with `dry_run=True` for the top recommended mitigation "
            "action from the runbook. NEVER run a destructive action with `dry_run=False` unless "
            "the engineer explicitly provided an approval token matching `APPROVE-INC-###`.\n"
            "4. Output a crisp structured synthesis with Root Cause, Ticket ID, Dry-Run Result, "
            "and whether human approval is needed for live remediation."
        ),
        tools=[create_incident_ticket, execute_remediation],
        before_tool_callback=remediation_policy_guardrail,
        after_tool_callback=tool_output_scrubber,
        output_key="rca_summary",
    )

    # --- Phase 3: Postmortem Generator / Critic Loop (REASONING tier) ---
    postmortem_writer = LlmAgent(
        name="postmortem_writer",
        model=cfg.model_for_agent("postmortem_writer"),
        description="Drafts and refines a blameless Markdown postmortem grounded in evidence.",
        instruction=(
            "You are the AcmeShop Postmortem Writer. Draft or revise a blameless Markdown "
            "postmortem using ONLY verified evidence from:\n"
            "- RCA Summary:\n{rca_summary?}\n\n"
            "- Log Findings:\n{log_findings?}\n\n"
            "- Metric Anomalies:\n{metric_anomalies?}\n\n"
            "- Previous Critic Feedback (if any):\n{critic_feedback?}\n\n"
            "Include ALL 6 mandatory Markdown sections:\n"
            "1. ## Incident Summary\n"
            "2. ## Customer Impact & SLO Breach\n"
            "3. ## Root Cause\n"
            "4. ## Timeline (with UTC timestamps)\n"
            "5. ## Remediation & Safety Guardrails\n"
            "6. ## Follow-up Action Items (concrete, owner-role assigned)\n"
        ),
        output_key="draft_postmortem",
    )

    postmortem_critic = LlmAgent(
        name="postmortem_critic",
        model=cfg.model_for_agent("postmortem_critic"),
        description=(
            "Validates postmortem quality against a 6-point rubric and terminates the loop."
        ),
        instruction=(
            "You are the AcmeShop Postmortem Quality Critic. Review the drafted postmortem below "
            "against the RCA summary:\n\n"
            "Draft Postmortem:\n{draft_postmortem?}\n\n"
            "RCA Evidence:\n{rca_summary?}\n\n"
            "Check all 6 criteria:\n"
            "1. Incident Summary clearly states incident ID, service, and severity.\n"
            "2. Customer Impact & SLO Breach cites quantitative metric values.\n"
            "3. Root Cause matches the verified evidence without speculation.\n"
            "4. Timeline includes concrete UTC timestamps.\n"
            "5. Remediation & Safety Guardrails notes dry-run / approval status.\n"
            "6. Follow-up Action Items are concrete and preventive.\n\n"
            "If ALL 6 criteria pass, call `approve_postmortem(verdict='APPROVED', "
            "checklist_summary=...)` immediately to finish the loop, then present a concise final "
            "sign-off alongside the approved postmortem.\n"
            "If ANY criterion is missing or weak, DO NOT call `approve_postmortem`; instead "
            "output specific revision bullet points for the writer."
        ),
        tools=[approve_postmortem],
        output_key="critic_feedback",
    )

    postmortem_refinement_loop = LoopAgent(
        name="postmortem_refinement_loop",
        description=(
            "Iteratively drafts and critiques the postmortem until approved (max 3 passes)."
        ),
        sub_agents=[postmortem_writer, postmortem_critic],
        max_iterations=3,
    )

    # --- Full Triage Sequential Pipeline ---
    incident_triage_pipeline = SequentialAgent(
        name="incident_triage_pipeline",
        description=(
            "End-to-end synthetic incident triage pipeline: parallel log/metric/runbook "
            "investigation -> root cause synthesis & guarded remediation -> writer/critic "
            "postmortem refinement loop."
        ),
        sub_agents=[
            parallel_investigation,
            root_cause_synthesizer,
            postmortem_refinement_loop,
        ],
        after_agent_callback=auto_save_session_to_memory,
    )

    # --- Root Coordinator Agent (FAST tier) ---
    coordinator = LlmAgent(
        name="acmeops_coordinator",
        model=cfg.model_for_agent("acmeops_coordinator"),
        description=(
            "Front-door coordinator for AcmeShop synthetic incident triage and ops queries."
        ),
        instruction=(
            "You are AcmeOps, an on-call incident triage and postmortem assistant for the "
            "fictional AcmeShop synthetic demo environment.\n\n"
            "Engineer Context (from user-scoped state if set):\n"
            "- On-call engineer: {user:oncall_engineer?}\n"
            "- Preferred verbosity: {user:preferred_verbosity?}\n\n"
            "How to handle requests:\n"
            "- If the user asks what incidents are active, call `list_active_incidents`.\n"
            "- If the user introduces themselves or sets output preferences, call "
            "`set_engineer_preferences`.\n"
            "- If the user asks to investigate, triage, diagnose, or write a postmortem for an "
            "incident or service (checkout-api, inventory-worker, search-gateway), delegate to "
            "`incident_triage_pipeline`.\n"
            "- If the user explicitly provides an approval token (e.g., APPROVE-INC-101) to run "
            "a live remediation, call `execute_remediation` directly with `dry_run=False` and "
            "the provided `approval_token`.\n"
            "- Use `load_memory` (in addition to preloaded memory) when asked about previous "
            "sessions or earlier incident investigations.\n"
            "- Never fabricate metrics, logs, or approvals outside tool outputs."
        ),
        tools=[
            list_active_incidents,
            set_engineer_preferences,
            execute_remediation,
            preload_memory,
            load_memory,
        ],
        sub_agents=[incident_triage_pipeline],
        before_model_callback=pii_model_guardrail,
        before_tool_callback=remediation_policy_guardrail,
        after_tool_callback=tool_output_scrubber,
        after_agent_callback=auto_save_session_to_memory,
    )

    # --- ADK App & Plugins ---
    observability_plugin = ObservabilityPlugin(
        log_level=cfg.log_level,
        enable_otel_console=cfg.enable_otel_console,
        pii_scrubber=pii_scrubber,
    )
    plugins: list[BasePlugin] = [
        observability_plugin,
        MemoryPersistencePlugin(),
    ]
    if cfg.enable_adk_logging_plugin:
        plugins.append(LoggingPlugin())

    adk_app = App(
        name=cfg.app_name,
        root_agent=coordinator,
        plugins=plugins,
        context_cache_config=ContextCacheConfig(
            min_tokens=2048,
            ttl_seconds=600,
            cache_intervals=10,
        ),
        events_compaction_config=EventsCompactionConfig(
            compaction_interval=6,
            overlap_size=2,
        ),
    )

    return coordinator, adk_app, observability_plugin


root_agent, app, observability_plugin = build_agent_system()
