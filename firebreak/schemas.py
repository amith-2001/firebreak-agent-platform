"""Named input/output schemas that skill contracts refer to.

A contract says `io.output: verification_verdict.v1`; the runtime validates every
output against that schema and replaces invalid output with the schema's safe
fallback, so a malformed model response can never become an approval.
"""
from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field


class Box(BaseModel):
    model_config = ConfigDict(extra="forbid")
    label: str
    x0: float
    y0: float
    x1: float
    y1: float


class Measurement(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pitch_mm: float
    wire_mm: float
    aperture_mm: float
    aperture_low_mm: float
    aperture_high_mm: float
    period_px: float
    px_per_mm: float
    scale_method: str
    periodicity_snr: float
    contrast: float


class VentEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid")
    image_quality: Literal["good", "poor"]
    quality_issues: list[str] = Field(default_factory=list)
    scale_reference: Literal["detected", "missing", "assumed", "not_needed"]
    mesh_visibility: Literal["clear", "partial", "none", "unknown"]
    measurement: Optional[Measurement] = None


Outcome = Literal["verified", "needs_retake", "remediation_required", "referred", "verification_pending"]


class VerificationVerdict(BaseModel):
    model_config = ConfigDict(extra="forbid")
    outcome: Outcome
    reason_code: str
    reason: str
    guidance: Optional[str] = None
    evidence: VentEvidence
    boxes: list[Box] = Field(default_factory=list)
    provider: str = "unknown"


class VentInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    evidence_id: str
    image_path: str
    image_sha: str


class TriageInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    referral_id: str


class TriageOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    referral_id: str
    priority: Literal["low", "medium", "high"]
    category: str
    summary: str
    recommended_action: Literal["approve", "reject", "request_retake", "inspect_onsite"]
    evidence_cited: list[str] = Field(default_factory=list)
    provider: str = "unknown"


SCHEMAS: dict[str, type[BaseModel]] = {
    "vent_evidence.v1": VentInput,
    "verification_verdict.v1": VerificationVerdict,
    "triage_input.v1": TriageInput,
    "triage_output.v1": TriageOutput,
}


def safe_output(schema: str, reason_code: str, reason: str, inputs: dict | None = None) -> dict:
    """The fallback a schema uses when a skill errors or returns invalid output."""
    if schema == "verification_verdict.v1":
        outcome = "verification_pending" if reason_code == "provider_unavailable" else "referred"
        return VerificationVerdict(
            outcome=outcome,
            reason_code=reason_code,
            reason=reason,
            evidence=VentEvidence(image_quality="good", scale_reference="missing", mesh_visibility="unknown"),
            provider="runtime",
        ).model_dump()
    if schema == "triage_output.v1":
        return TriageOutput(
            referral_id=(inputs or {}).get("referral_id", "unknown"),
            priority="high",
            category="triage_failed",
            summary=f"Automatic triage failed ({reason_code}); review manually.",
            recommended_action="inspect_onsite",
            provider="runtime",
        ).model_dump()
    raise KeyError(schema)
