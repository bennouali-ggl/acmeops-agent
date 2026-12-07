"""Configuration settings for the AcmeOps multi-agent system."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

_REPO_ENV = Path(__file__).resolve().parent.parent / ".env"
if _REPO_ENV.is_file():
    load_dotenv(_REPO_ENV)
load_dotenv()

VALID_SERVICES: tuple[str, ...] = (
    "checkout-api",
    "inventory-worker",
    "search-gateway",
)

DESTRUCTIVE_ACTIONS: frozenset[str] = frozenset(
    {
        "rollback_deploy",
        "restart_pods",
        "purge_dlq",
        "flush_cache",
    }
)

SAFE_ACTIONS: frozenset[str] = frozenset(
    {
        "scale_db_pool",
        "disable_feature_flag",
        "pause_dead_letter_retries",
        "enable_schema_compat_adapter",
        "warm_cache",
        "enable_request_coalescing",
    }
)


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    """Runtime settings loaded from environment variables."""

    app_name: str = "acmeops"
    model_name: str = field(
        default_factory=lambda: os.getenv("ACMEOPS_MODEL", "gemini-3.5-flash-lite")
    )
    environment: str = field(default_factory=lambda: os.getenv("ACMEOPS_ENV", "local"))
    session_db_url: str | None = field(default_factory=lambda: os.getenv("SESSION_DB_URL"))
    enable_otel_console: bool = field(
        default_factory=lambda: _env_bool("ENABLE_OTEL_CONSOLE", False)
    )
    enable_adk_logging_plugin: bool = field(
        default_factory=lambda: _env_bool("ENABLE_ADK_LOGGING_PLUGIN", True)
    )
    log_level: str = field(default_factory=lambda: os.getenv("LOG_LEVEL", "INFO"))


def get_settings() -> Settings:
    """Return a fresh Settings snapshot from the current environment."""
    return Settings()
