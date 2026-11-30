"""Frozen Pydantic v2 schemas and enums (docs/design_doc.md Section 3)."""

from enum import StrEnum

from pydantic import BaseModel


class IncidentState(StrEnum):
    DETECTED = "DETECTED"
    INVESTIGATING = "INVESTIGATING"
    VERIFYING = "VERIFYING"
    SKEPTIC_REVIEW = "SKEPTIC_REVIEW"
    PLANNING = "PLANNING"
    SHADOW_TESTING = "SHADOW_TESTING"
    AWAITING_APPROVAL = "AWAITING_APPROVAL"
    REMEDIATING = "REMEDIATING"
    VALIDATING = "VALIDATING"
    RESOLVED = "RESOLVED"
    POSTMORTEM_READY = "POSTMORTEM_READY"
    DRY_RUN_COMPLETE = "DRY_RUN_COMPLETE"
    ESCALATED = "ESCALATED"


class HypothesisCategory(StrEnum):
    bad_deploy = "bad_deploy"
    config_change = "config_change"
    dependency_slow = "dependency_slow"
    resource_exhaustion = "resource_exhaustion"
    traffic_spike = "traffic_spike"
    unknown = "unknown"


class HypothesisStatus(StrEnum):
    supported = "supported"
    refuted = "refuted"
    untested = "untested"


class SkepticVerdict(StrEnum):
    upheld = "upheld"
    weakened = "weakened"
    refuted = "refuted"


class ActionType(StrEnum):
    rollback = "rollback"
    restart = "restart"
    scale = "scale"
    set_config = "set_config"
    escalate = "escalate"


class RiskTier(StrEnum):
    low = "low"
    medium = "medium"
    high = "high"


class PolicyVerdict(StrEnum):
    allow = "allow"
    deny = "deny"


class CitationItem(BaseModel):
    evidence_id: str
    excerpt: str


class HypothesisDraft(BaseModel):
    id: str
    title: str
    category: HypothesisCategory
    status: HypothesisStatus
    confidence: float
    citations: list[CitationItem]
    refuting_evidence_ids: list[str]
    reasoning: str
    suggested_action_type: ActionType


class InvestigationOutput(BaseModel):
    hypotheses: list[HypothesisDraft]
    injection_detected: bool
    injection_evidence_ids: list[str]


class SkepticOutput(BaseModel):
    target_hypothesis_id: str
    verdict: SkepticVerdict
    counter_citations: list[CitationItem]
    alternative_explanation: str


class ActionProposal(BaseModel):
    action_type: ActionType
    service: str
    target_version: str | None = None
    replicas: int | None = None
    config_key: str | None = None
    config_value: str | None = None
    reason: str | None = None
    rationale: str
    expected_effect: str
    rollback_plan: str


class PlannerOutput(BaseModel):
    primary: ActionProposal
    fallback: ActionProposal


class PolicyResult(BaseModel):
    decision: PolicyVerdict
    risk: RiskTier
    reason: str
    requires_confirmation_phrase: bool


class ShadowMetrics(BaseModel):
    rps: float
    error_rate: float
    p95_ms: float
    memory_mb: float


class ShadowTestResult(BaseModel):
    passed: bool
    before: ShadowMetrics
    after: ShadowMetrics
    reason: str
