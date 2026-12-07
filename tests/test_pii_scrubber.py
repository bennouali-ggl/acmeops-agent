"""Unit tests for active PII scrubbing (LocalPIIScrubber and CloudDLPScrubber)."""

from __future__ import annotations

from types import SimpleNamespace

from acmeops.config import Settings
from acmeops.data_store import load_synthetic_dataset
from acmeops.pii_scrubber import CloudDLPScrubber, LocalPIIScrubber, build_pii_scrubber


def test_local_pii_scrubber_redacts_pii_and_secrets_in_place() -> None:
    scrubber = LocalPIIScrubber()
    raw = (
        "Contact jane.doe@example.org or 415-555-0199 from 10.24.8.12 "
        "with SSN 123-45-6789 and Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9."
    )
    res = scrubber.scrub_text(raw)
    assert res.redactions_count == 5
    assert "jane.doe@example.org" not in res.text
    assert "415-555-0199" not in res.text
    assert "10.24.8.12" not in res.text
    assert "123-45-6789" not in res.text
    assert "eyJhbGci" not in res.text
    assert "[REDACTED:EMAIL_ADDRESS]" in res.text
    assert "[REDACTED:PHONE_NUMBER]" in res.text
    assert "[REDACTED:IP_ADDRESS]" in res.text
    assert "[REDACTED:US_SOCIAL_SECURITY_NUMBER]" in res.text
    assert "[REDACTED:AUTH_TOKEN]" in res.text


def test_local_pii_scrubber_has_zero_false_positives_on_synthetic_dataset() -> None:
    scrubber = LocalPIIScrubber()
    _, count, redacted_types = scrubber.scrub_structure(load_synthetic_dataset())
    assert count == 0
    assert redacted_types == []


def test_cloud_dlp_scrubber_calls_deidentify_content() -> None:
    captured_requests = []

    class FakeDlpClient:
        def deidentify_content(self, *, request):
            captured_requests.append(request)
            text = request["item"]["value"].replace("alice@example.com", "[EMAIL_ADDRESS]")
            return SimpleNamespace(
                item=SimpleNamespace(value=text),
                overview=SimpleNamespace(
                    transformation_summaries=[
                        SimpleNamespace(
                            info_type=SimpleNamespace(name="EMAIL_ADDRESS"),
                            results=[SimpleNamespace(count=1)],
                        )
                    ]
                ),
            )

    scrubber = CloudDLPScrubber(project_id="synthetic-demo-proj", dlp_client=FakeDlpClient())
    res = scrubber.scrub_text("Notify alice@example.com about INC-101.")

    assert res.backend == "cloud_dlp"
    assert res.text == "Notify [EMAIL_ADDRESS] about INC-101."
    assert res.redactions_count == 1
    assert "EMAIL_ADDRESS" in res.redacted_types
    assert captured_requests[0]["parent"] == "projects/synthetic-demo-proj"


def test_cloud_dlp_scrubber_falls_back_to_local_on_rpc_error() -> None:
    class FailingDlpClient:
        def deidentify_content(self, *, request):
            raise RuntimeError("simulated DLP outage")

    scrubber = CloudDLPScrubber(project_id="synthetic-demo-proj", dlp_client=FailingDlpClient())
    res = scrubber.scrub_text("Notify alice@example.com about INC-101.")
    assert res.backend == "local_active_scrubber"
    assert "[REDACTED:EMAIL_ADDRESS]" in res.text
    assert "alice@example.com" not in res.text


def test_build_pii_scrubber_selects_backend_from_settings() -> None:
    local = build_pii_scrubber(Settings(enable_cloud_dlp=False, gcp_project=None))
    assert isinstance(local, LocalPIIScrubber)

    dlp = build_pii_scrubber(Settings(enable_cloud_dlp=True, gcp_project="synthetic-demo-proj"))
    assert isinstance(dlp, CloudDLPScrubber)
