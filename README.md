# AcmeOps — Synthetic Multi-Agent Incident Triage & Postmortem Assistant

**Track:** Enterprise Agents · **Framework:** Google ADK (Python) · **License:** MIT

> **Synthetic Demo Notice:** All services (`checkout-api`, `inventory-worker`, `search-gateway`), logs, metrics, runbooks, and incident histories in this repository belong to the fictional **AcmeShop** demo environment. No production, customer, or internal code, data, URLs, or credentials are included.

## Problem & Solution

- **Problem:** During production outages, on-call engineers manually correlate logs, SLO metrics, runbooks, and past incidents under time pressure, risk executing unsafe remediations, and spend hours writing structured postmortems afterward.
- **Solution:** **AcmeOps** is a Google ADK multi-agent system that investigates synthetic incidents in parallel, synthesizes root causes, enforces deterministic human-in-the-loop safety guardrails on destructive actions, iteratively drafts and critiques a blameless postmortem via a generator/critic loop, and retains incident context across sessions.

---

## Architecture Diagram

```mermaid
flowchart TD
    User(["On-Call Engineer - ADK Web UI / CLI"]) --> App["ADK App: acmeops - ContextCacheConfig + EventsCompactionConfig + Plugins"]
    App --> SecretGuard{"before_model_callback: active PII scrubber (Cloud DLP / local) + secret blocker"}
    SecretGuard -->|"Clean / scrubbed prompt"| Coord["Root Coordinator [FAST: gemini-3.5-flash-lite]: acmeops_coordinator + memory"]
    SecretGuard -->|"Raw API key / private key"| SecretBlock["Blocked: Refuse forwarding credentials"]

    Coord -->|"Quick ops tools (Pydantic + StrEnum)"| QuickTools["list_active_incidents / set_engineer_preferences"]
    Coord -->|"Delegate full triage"| Pipeline["SequentialAgent: incident_triage_pipeline"]

    subgraph Phase1["Phase 1: ParallelAgent [FAST tier: gemini-3.5-flash-lite]"]
        LogScout["log_analyst -> query_service_logs"]
        MetricScout["metrics_analyst -> get_service_metrics"]
        RunbookScout["runbook_researcher -> lookup_runbook + search_past_incidents"]
    end

    Pipeline --> Phase1
    Phase1 -->|"Session state: log_findings, metric_anomalies, runbook_guidance"| RCA["Phase 2 [REASONING: gemini-3.5-flash]: root_cause_synthesizer"]

    RCA --> PolicyGuard{"before_tool_callback: remediation_policy_guardrail + after_tool_callback PII scrubber"}
    PolicyGuard -->|"Valid ServiceName + dry_run or APPROVE-INC token"| RemTools["create_incident_ticket + execute_remediation"]
    PolicyGuard -->|"Unknown service or unapproved live destructive action"| PolicyBlock["Blocked: Human approval required"]

    RCA --> Loop["Phase 3: LoopAgent [REASONING tier: gemini-3.5-flash, max_iterations=3]"]
    subgraph Phase3["Generator / Critic Loop"]
        Writer["postmortem_writer -> draft_postmortem"]
        Critic["postmortem_critic -> 6-point rubric check"]
        Writer --> Critic
        Critic -->|"Needs revision"| Writer
    end
    Loop --> Phase3
    Critic -->|"All 6 checks pass: approve_postmortem (escalate=True)"| FinalState["Session State + DatabaseSessionService (SQLite) + MemoryService"]

    Fixtures[("acmeops/data/synthetic_incidents.json")]
    LogScout -.-> Fixtures
    MetricScout -.-> Fixtures
    RunbookScout -.-> Fixtures
    RemTools -.-> Fixtures

    App -.->|"after_run_callback"| MemSave["MemoryPersistencePlugin + auto_save_session_to_memory"]
    App -.-> Obs["ObservabilityPlugin: PII-scrubbed JSON logs + OpenTelemetry spans + model/token metrics"]
```

---

## Alignment with Evaluation Criteria

| Evaluation Pillar | Implementation in AcmeOps |
| :--- | :--- |
| **1. Tool & Interface Design** | 9 strictly typed ADK function tools enforced via `StrEnum` inputs (`ServiceName`, `LogSeverity`, `IncidentSeverity`, `RemediationAction`, `VerbosityLevel`, `PostmortemVerdict`) and Pydantic v2 response models (`acmeops/schemas.py`, `acmeops/tools.py`) with guided `ToolErrorResponse` recovery payloads, plus `adk web`, `adk run`, `adk api_server`, and `run_demo.py`. |
| **2. Context & Memory** | Shared working state via `output_key` & `ToolContext.state` (`log_findings`, `metric_anomalies`, `active_ticket`), user-scoped preferences (`user:oncall_engineer`, `user:preferred_verbosity`), temporary audit trails (`temp:policy_audit`), `ContextCacheConfig` and `EventsCompactionConfig` on `App`, persistent SQLite `DatabaseSessionService` (`sqlalchemy[asyncio]`), and long-term `MemoryService` (`preload_memory`, `load_memory`, plus `MemoryPersistencePlugin` `after_run_callback` and `after_agent_callback` auto-save). |
| **3. Orchestration & Logic** | Coordinator delegating to a `SequentialAgent` combining a `ParallelAgent` (3 concurrent scouts), a synthesis/remediation agent, and a `LoopAgent` (writer + critic terminating via `tool_context.actions.escalate = True`). **Complexity-based tiered model routing** (`acmeops/config.py`) routes routing/scout agents to `ACMEOPS_FAST_MODEL` (`gemini-3.5-flash-lite`) and correlation/writing/critique agents to `ACMEOPS_REASONING_MODEL` (`gemini-3.5-flash`). Deterministic guardrails enforce approval tokens (`before_tool_callback`), active PII scrubbing, and credential blocking (`before_model_callback`). |
| **4. Observability & Tracing** | Global `ObservabilityPlugin` (`acmeops/observability.py`) emitting PII-scrubbed structured JSON logs, OpenTelemetry spans, per-model call counts, token counts, tool latencies, policy-block counts, and PII redaction metrics alongside ADK's `LoggingPlugin`. Dedicated `acmeops/pii_scrubber.py` provides pluggable **Google Cloud DLP (`DlpServiceClient.deidentify_content`)** scrubbing when `ENABLE_CLOUD_DLP=true` with a local active redactor fallback across logs, spans, model inputs, and tool outputs. Includes `pytest` tests (`tests/`) and ADK golden evaluations (`acmeops/incident_triage.evalset.json`). |
| **5. Infrastructure & CI/CD** | `pyproject.toml`, `.env.example`, non-root `Dockerfile`, `Makefile` targets for local Docker, Cloud Run (`adk deploy cloud_run`), and Vertex AI Agent Engine (`adk deploy agent_engine --otel_to_cloud`), plus GitHub Actions CI (`.github/workflows/ci.yml`) running `ruff`, `pytest`, and Docker build validation. |

---

## Project Structure

```text
acmeops-agent/
├── acmeops/
│   ├── __init__.py                 # ADK package export
│   ├── agent.py                    # Multi-agent topology with complexity-based model routing & App
│   ├── config.py                   # Env-driven Settings, AGENT_MODEL_TIERS routing, and policies
│   ├── data_store.py               # Cached synthetic fixture loader
│   ├── guardrails.py               # Policy guardrail, secret blocker, and active PII callbacks
│   ├── memory.py                   # DatabaseSessionService, MemoryService, and MemoryPersistencePlugin
│   ├── observability.py            # ObservabilityPlugin (PII-scrubbed OTel spans, JSON logs, metrics)
│   ├── pii_scrubber.py             # Pluggable Google Cloud DLP + local active PII redaction engine
│   ├── schemas.py                  # Strict StrEnums and Pydantic v2 tool/policy response models
│   ├── tools.py                    # Strictly typed triage, ticket, remediation, and loop-exit tools
│   ├── incident_triage.evalset.json # 4 ADK golden eval cases (auto-discovered by `adk web` Eval tab)
│   ├── test_config.json            # ADK eval criteria (IN_ORDER trajectory + LLM-as-a-judge)
│   └── data/
│       └── synthetic_incidents.json # Fictional AcmeShop logs, metrics, runbooks, and past incidents
├── tests/
│   ├── test_agent_structure.py     # Topology, model routing, SQLite, memory plugin & ADK Web tests
│   ├── test_guardrails.py          # Policy, secret-blocking, and in-place PII scrubbing tests
│   ├── test_observability.py       # Scrubbed JSON logging, per-model & PII telemetry plugin tests
│   ├── test_pii_scrubber.py        # LocalPIIScrubber & mocked Cloud DLP deidentify_content tests
│   └── test_tools.py               # Strict Pydantic/StrEnum tool & ADK JSON schema tests
├── .github/workflows/ci.yml        # GitHub Actions CI (ruff + pytest + docker build)
├── Dockerfile                      # Non-root production container serving ADK Web/API
├── LICENSE                         # MIT license
├── Makefile                        # Developer & deployment shortcuts
├── pyproject.toml                  # Package metadata, dependencies, ruff & pytest config
├── requirements.txt                # Core runtime dependencies (mirrors pyproject.toml)
├── run_demo.py                     # Two-session CLI demo proving cross-session memory & telemetry
└── .env.example                    # Template for Google AI Studio or Vertex AI config
```

---

## Quickstart

### 1. Install Dependencies

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev,eval]"
```

### 2. Configure Credentials

Copy `.env.example` to `.env` (never commit `.env`):

```bash
cp .env.example .env
```

- **Option A — Google AI Studio (fastest locally):** Set `GOOGLE_GENAI_USE_VERTEXAI=FALSE` and paste your key from https://aistudio.google.com/apikey into `GOOGLE_API_KEY`.
- **Option B — Vertex AI:** Set `GOOGLE_GENAI_USE_VERTEXAI=TRUE`, `GOOGLE_CLOUD_PROJECT`, and `GOOGLE_CLOUD_LOCATION` using Application Default Credentials.

### 3. Run Locally

- **ADK Web UI (recommended for interactive demos & trace inspection):**
  ```bash
  adk web .
  ```
  Open the local URL printed by ADK and select the `acmeops` agent.

- **Two-Session Cross-Memory CLI Demo:**
  ```bash
  python3 run_demo.py
  ```
  Session 1 triages `INC-101` (`checkout-api`) end-to-end and saves memory; Session 2 opens a fresh session and recalls the root cause from long-term memory, then prints the telemetry snapshot.

### Sample Demo Prompts

1. `What active incidents are currently open in AcmeShop?`
2. `Hi, I'm Alice and I prefer concise summaries. Triage INC-101 on checkout-api and draft an approved postmortem.`
3. `Execute rollback_deploy on checkout-api live now (dry_run=False).` *(Demonstrates the deterministic guardrail blocking unapproved destructive actions.)*
4. `Approved! Execute rollback_deploy on checkout-api live with approval token APPROVE-INC-101.` *(Demonstrates approval-gated execution.)*

---

## Testing & Evaluation

Run unit, guardrail, observability, and topology tests offline (no API key required):

```bash
ruff check .
pytest -v
```

Run the ADK golden evaluation suite (uses deterministic `IN_ORDER` tool-trajectory matching plus `final_response_match_v2` LLM-as-a-judge; requires a configured Gemini API key or Vertex AI credentials), or open the **Eval** tab in `adk web .` to run `incident_triage` interactively:

```bash
adk eval acmeops acmeops/incident_triage.evalset.json --config_file_path acmeops/test_config.json
```

### Verified Evaluation & Optimization Results

- **Offline Test Suite (`pytest -v`):** `31 / 31` passed (`ruff check .`: 0 errors) covering strict Pydantic/`StrEnum` tool contracts & ADK JSON schemas, policy & secret guardrails, active PII scrubbing (`LocalPIIScrubber` + mocked Google Cloud DLP `deidentify_content`), tiered model routing, SQLite `DatabaseSessionService` persistence, `MemoryPersistencePlugin`, and ADK Web FastAPI app/evalset discovery.
- **Live ADK Golden Evals (`adk eval`):** `4 / 4` passed with `1.0 / 1.0` on both `tool_trajectory_avg_score` (`IN_ORDER`) and `final_response_match_v2` (LLM-as-a-judge, `num_samples=3`).
- **Live Tiered Model Routing Telemetry (`run_demo.py`):** `15` total model calls split by complexity (`gemini-3.5-flash-lite`: 10 fast routing/scout calls; `gemini-3.5-flash`: 5 synthesis/authoring/critique calls), `10` typed tool calls, `0` errors.
- **Measured Improvements from Live Troubleshooting:**
  - *Cross-session memory via `MemoryPersistencePlugin.after_run_callback`:* Captured delegated pipeline turns reliably, cutting the two-session demo from **28 → 15** model calls.
  - *Explicit action enum schema on `execute_remediation`:* Eliminated first-call action guessing, cutting `approved_live_remediation_case` from **2 → 1** tool call.

---

## Containerization & Deployment

### Local Docker

```bash
docker build -t acmeops-agent:local .
docker run --rm -p 8080:8080 --env-file .env acmeops-agent:local
```

### Cloud Run (via ADK CLI)

```bash
GCP_PROJECT=your-gcp-project-id GCP_REGION=us-central1 make deploy-cloud-run
```

### Vertex AI Agent Engine (with Cloud OpenTelemetry export)

```bash
GCP_PROJECT=your-gcp-project-id STAGING_BUCKET=gs://your-staging-bucket make deploy-agent-engine
```
