"""Active PII and sensitive data scrubbing with optional Google Cloud DLP backend."""

from __future__ import annotations

import logging
import re
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict, Field

from acmeops.config import Settings

logger = logging.getLogger("acmeops.pii_scrubber")

CLOUD_DLP_INFO_TYPES: tuple[str, ...] = (
    "EMAIL_ADDRESS",
    "PHONE_NUMBER",
    "CREDIT_CARD_NUMBER",
    "US_SOCIAL_SECURITY_NUMBER",
    "IP_ADDRESS",
    "AUTH_TOKEN",
    "GCP_API_KEY",
)

# Ordered from most specific (credentials/keys) to general PII patterns.
LOCAL_PII_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "PRIVATE_KEY",
        re.compile(
            r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)"
        ),
    ),
    ("GCP_API_KEY", re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b")),
    ("GITHUB_PAT", re.compile(r"\b(?:github_pat|ghp)_[A-Za-z0-9_]{20,}\b")),
    ("API_SECRET", re.compile(r"\bsk-[A-Za-z0-9]{20,}\b")),
    ("AUTH_TOKEN", re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._\-]{16,}\b")),
    (
        "EMAIL_ADDRESS",
        re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
    ),
    (
        "US_SOCIAL_SECURITY_NUMBER",
        re.compile(r"\b(?!000|666|9\d\d)\d{3}-(?!00)\d{2}-(?!0000)\d{4}\b"),
    ),
    (
        "CREDIT_CARD_NUMBER",
        re.compile(r"\b(?:\d{4}[-\s]?){3}\d{4}\b"),
    ),
    (
        "PHONE_NUMBER",
        re.compile(r"(?<!\w)(?:\+?1[-.\s]?)?\(?\d{3}\)?[-.\s]\d{3}[-.\s]\d{4}\b"),
    ),
    (
        "IP_ADDRESS",
        re.compile(
            r"\b(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)\b"
        ),
    ),
)


class ScrubResult(BaseModel):
    """Structured outcome of an active PII scrubbing operation."""

    model_config = ConfigDict(extra="forbid")

    text: str
    redactions_count: int = Field(default=0, ge=0)
    redacted_types: list[str] = Field(default_factory=list)
    backend: str = "local_active_scrubber"


class PIIScrubber(Protocol):
    """Protocol for pluggable active PII scrubbing backends."""

    backend_name: str

    def scrub_text(self, text: str) -> ScrubResult:
        """Actively redact sensitive data from text and return a ScrubResult."""
        ...

    def scrub_structure(self, value: Any) -> tuple[Any, int, list[str]]:
        """Recursively redact sensitive strings inside nested payloads."""
        ...


class LocalPIIScrubber:
    """In-process active redactor replacing PII and secrets with typed placeholders."""

    backend_name: str = "local_active_scrubber"

    def scrub_text(self, text: str) -> ScrubResult:
        if not text:
            return ScrubResult(text=text, backend=self.backend_name)

        redacted_text = text
        total_redactions = 0
        found_types: list[str] = []

        for info_type, pattern in LOCAL_PII_PATTERNS:
            redacted_text, count = pattern.subn(f"[REDACTED:{info_type}]", redacted_text)
            if count > 0:
                total_redactions += count
                if info_type not in found_types:
                    found_types.append(info_type)

        return ScrubResult(
            text=redacted_text,
            redactions_count=total_redactions,
            redacted_types=found_types,
            backend=self.backend_name,
        )

    def scrub_structure(self, value: Any) -> tuple[Any, int, list[str]]:
        return _scrub_recursive(self, value)


class CloudDLPScrubber:
    """Active PII scrubber backed by Google Cloud Sensitive Data Protection (Cloud DLP).

    Uses `DlpServiceClient.deidentify_content` with `replace_with_info_type_config`
    to scrub configured InfoTypes before logs, traces, or LLM prompts are emitted.
    Falls back cleanly to LocalPIIScrubber if Cloud DLP is unavailable at runtime.
    """

    backend_name: str = "cloud_dlp"

    def __init__(
        self,
        project_id: str,
        *,
        info_types: tuple[str, ...] = CLOUD_DLP_INFO_TYPES,
        dlp_client: Any | None = None,
        fallback: LocalPIIScrubber | None = None,
    ) -> None:
        self.project_id = project_id
        self.info_types = info_types
        self._client = dlp_client
        self._fallback = fallback or LocalPIIScrubber()

    def _get_client(self) -> Any:
        if self._client is None:
            from google.cloud import dlp_v2  # type: ignore[import-not-found]

            self._client = dlp_v2.DlpServiceClient()
        return self._client

    def scrub_text(self, text: str) -> ScrubResult:
        if not text:
            return ScrubResult(text=text, backend=self.backend_name)

        try:
            client = self._get_client()
            parent = f"projects/{self.project_id}"
            inspect_config = {
                "info_types": [{"name": info_type} for info_type in self.info_types]
            }
            deidentify_config = {
                "info_type_transformations": {
                    "transformations": [
                        {
                            "primitive_transformation": {
                                "replace_with_info_type_config": {}
                            }
                        }
                    ]
                }
            }
            response = client.deidentify_content(
                request={
                    "parent": parent,
                    "deidentify_config": deidentify_config,
                    "inspect_config": inspect_config,
                    "item": {"value": text},
                }
            )
            scrubbed_text = str(response.item.value)
            summaries = getattr(getattr(response, "overview", None), "transformation_summaries", [])
            redactions = 0
            found_types: list[str] = []
            for summary in summaries or []:
                info_type_obj = getattr(summary, "info_type", None)
                info_name = getattr(info_type_obj, "name", None)
                for result in getattr(summary, "results", []) or []:
                    count = int(getattr(result, "count", 0) or 0)
                    redactions += count
                    if count > 0 and info_name and info_name not in found_types:
                        found_types.append(str(info_name))

            if redactions == 0 and scrubbed_text != text:
                redactions = 1
                found_types.append("CLOUD_DLP_TRANSFORMED")

            # Defense-in-depth: also run local secret patterns on the de-identified output.
            local_pass = self._fallback.scrub_text(scrubbed_text)
            combined_types = list(dict.fromkeys([*found_types, *local_pass.redacted_types]))
            return ScrubResult(
                text=local_pass.text,
                redactions_count=redactions + local_pass.redactions_count,
                redacted_types=combined_types,
                backend=self.backend_name,
            )
        except Exception:
            logger.warning(
                "Cloud DLP deidentify_content unavailable; using LocalPIIScrubber fallback",
                exc_info=True,
                extra={"event": "cloud_dlp_fallback"},
            )
            return self._fallback.scrub_text(text)

    def scrub_structure(self, value: Any) -> tuple[Any, int, list[str]]:
        return _scrub_recursive(self, value)


def _scrub_recursive(scrubber: PIIScrubber, value: Any) -> tuple[Any, int, list[str]]:
    if isinstance(value, str):
        res = scrubber.scrub_text(value)
        return res.text, res.redactions_count, res.redacted_types

    if isinstance(value, BaseModel):
        dumped = value.model_dump(mode="json")
        return _scrub_recursive(scrubber, dumped)

    if isinstance(value, dict):
        total = 0
        types_seen: list[str] = []
        cleaned: dict[Any, Any] = {}
        for key, item in value.items():
            scrubbed_item, count, item_types = _scrub_recursive(scrubber, item)
            cleaned[key] = scrubbed_item
            total += count
            for info_type in item_types:
                if info_type not in types_seen:
                    types_seen.append(info_type)
        return cleaned, total, types_seen

    if isinstance(value, list):
        total = 0
        types_seen = []
        cleaned_list: list[Any] = []
        for item in value:
            scrubbed_item, count, item_types = _scrub_recursive(scrubber, item)
            cleaned_list.append(scrubbed_item)
            total += count
            for info_type in item_types:
                if info_type not in types_seen:
                    types_seen.append(info_type)
        return cleaned_list, total, types_seen

    return value, 0, []


def build_pii_scrubber(settings: Settings | None = None) -> PIIScrubber:
    """Build CloudDLPScrubber when enabled with a GCP project, else LocalPIIScrubber."""
    if settings and settings.enable_cloud_dlp and settings.gcp_project:
        return CloudDLPScrubber(project_id=settings.gcp_project)
    return LocalPIIScrubber()
