"""Configuration settings and complexity-based model routing for AcmeOps."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

from acmeops.schemas import ModelTier, RemediationAction, ServiceName

_REPO_ENV = Path(__file__).resolve().parent.parent / ".env"
if _REPO_ENV.is_file():
    load_dotenv(_REPO_ENV)
load_dotenv()

VALID_SERVICES: tuple[str, ...] = tuple(svc.value for svc in ServiceName)

DESTRUCTIVE_ACTIONS: frozenset[str] = frozenset(
    {
        RemediationAction.ROLLBACK_DEPLOY.value,
        RemediationAction.RESTART_PODS.value,
        RemediationAction.PURGE_DLQ.value,
        RemediationAction.FLUSH_CACHE.value,
    }
)

SAFE_ACTIONS: frozenset[str] = frozenset(
    {
        RemediationAction.SCALE_DB_POOL.value,
        RemediationAction.DISABLE_FEATURE_FLAG.value,
        RemediationAction.PAUSE_DEAD_LETTER_RETRIES.value,
        RemediationAction.ENABLE_SCHEMA_COMPAT_ADAPTER.value,
        RemediationAction.WARM_CACHE.value,
        RemediationAction.ENABLE_REQUEST_COALESCING.value,
    }
)

# Strategic complexity-based model routing table:
# - FAST tier: low-latency routing, preference updates, and parallel tool retrieval scouts.
# - REASONING tier: multi-signal root-cause correlation, authoring, and rubric judgment.
AGENT_MODEL_TIERS: dict[str, ModelTier] = {
    "acmeops_coordinator": ModelTier.FAST,
    "log_analyst": ModelTier.FAST,
    "metrics_analyst": ModelTier.FAST,
    "runbook_researcher": ModelTier.FAST,
    "root_cause_synthesizer": ModelTier.REASONING,
    "postmortem_writer": ModelTier.REASONING,
    "postmortem_critic": ModelTier.REASONING,
}


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    """Runtime settings and tiered model routing loaded from environment variables."""

    app_name: str = "acmeops"
    fast_model: str = field(
        default_factory=lambda: os.getenv(
            "ACMEOPS_FAST_MODEL",
            os.getenv("ACMEOPS_MODEL", "gemini-3.5-flash-lite"),
        )
    )
    reasoning_model: str = field(
        default_factory=lambda: os.getenv("ACMEOPS_REASONING_MODEL", "gemini-3.5-flash")
    )
    environment: str = field(default_factory=lambda: os.getenv("ACMEOPS_ENV", "local"))
    session_db_url: str | None = field(default_factory=lambda: os.getenv("SESSION_DB_URL"))
    enable_otel_console: bool = field(
        default_factory=lambda: _env_bool("ENABLE_OTEL_CONSOLE", False)
    )
    enable_adk_logging_plugin: bool = field(
        default_factory=lambda: _env_bool("ENABLE_ADK_LOGGING_PLUGIN", True)
    )
    enable_cloud_dlp: bool = field(default_factory=lambda: _env_bool("ENABLE_CLOUD_DLP", False))
    gcp_project: str | None = field(default_factory=lambda: os.getenv("GOOGLE_CLOUD_PROJECT"))
    log_level: str = field(default_factory=lambda: os.getenv("LOG_LEVEL", "INFO"))

    def model_for_tier(self, tier: ModelTier) -> str:
        """Resolve the configured Gemini model name for a complexity tier."""
        if tier == ModelTier.REASONING:
            return self.reasoning_model
        return self.fast_model

    def model_for_agent(self, agent_name: str) -> str:
        """Route an agent to its designated complexity tier model."""
        tier = AGENT_MODEL_TIERS.get(agent_name, ModelTier.FAST)
        return self.model_for_tier(tier)


def get_settings() -> Settings:
    """Return a fresh Settings snapshot from the current environment."""
    return Settings()
