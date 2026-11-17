"""
RetailOps Platform - backend/incident_models.py

Pydantic schemas for the AI-Assisted Incident Investigation Workflow.

All AI outputs are strictly validated. Remediation actions are classified
as SAFE (auto-executable) or RISKY (requires human approval).
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any, List, Optional
from pydantic import BaseModel, Field, validator


# --------------------------------------------------------------------------- #
# Enums
# --------------------------------------------------------------------------- #
class IncidentSeverity(str, Enum):
    SEV1 = "SEV1"  # Critical - full outage
    SEV2 = "SEV2"  # Major - significant degradation
    SEV3 = "SEV3"  # Minor - limited impact
    SEV4 = "SEV4"  # Informational


class IncidentStatus(str, Enum):
    DETECTED = "detected"
    INVESTIGATING = "investigating"
    RCA_PENDING = "rca_pending"
    REMEDIATION_PENDING = "remediation_pending"
    REMEDIATING = "remediating"
    VERIFYING = "verifying"
    RESOLVED = "resolved"
    CLOSED = "closed"


class ActionType(str, Enum):
    RESTART_REPLICA = "restart_replica"
    SCALE_DEPLOYMENT = "scale_deployment"
    INITIATE_ROLLBACK = "initiate_rollback"
    CLEAR_CACHE = "clear_cache"
    CIRCUIT_BREAKER_OPEN = "circuit_breaker_open"
    CIRCUIT_BREAKER_CLOSE = "circuit_breaker_close"


class ActionRiskLevel(str, Enum):
    SAFE = "safe"           # Auto-executable without approval
    RISKY = "risky"         # Requires human approval
    BLOCKED = "blocked"     # Not allowed by AI


class TelemetrySource(str, Enum):
    PROMETHEUS = "prometheus"
    LOKI = "loki"
    TEMPO = "tempo"
    KUBERNETES = "kubernetes"


# --------------------------------------------------------------------------- #
# Pydantic Schemas
# --------------------------------------------------------------------------- #
class SLODeviation(BaseModel):
    """Detected SLO violation that triggers an incident."""
    metric_name: str = Field(..., description="e.g. http_request_duration_seconds")
    current_value: float = Field(..., description="Observed value")
    slo_threshold: float = Field(..., description="SLO target value")
    deviation_percent: float = Field(..., description="% deviation from SLO")
    detection_timestamp: str = Field(..., description="ISO 8601 timestamp")
    source: TelemetrySource = Field(default=TelemetrySource.PROMETHEUS)


class DependencyCheck(BaseModel):
    """Result of checking a system dependency."""
    component: str = Field(..., description="e.g. postgresql, payment-api, redis")
    status: str = Field(..., description="healthy | degraded | unhealthy")
    latency_ms: Optional[float] = Field(None, description="Observed latency in ms")
    error_rate: Optional[float] = Field(None, description="Error rate percentage")
    details: str = Field(..., description="Human-readable check result")


class EvidenceItem(BaseModel):
    """A piece of supporting evidence for root cause analysis."""
    source: TelemetrySource
    metric: str
    value: str
    timestamp: str
    correlation: str = Field(..., description="How this evidence relates to the incident")


class RCAResult(BaseModel):
    """Root Cause Analysis result from the AI agent."""
    probable_root_cause: str = Field(..., description="AI-determined root cause")
    confidence_level: str = Field(..., description="High | Medium | Low")
    confidence_score: float = Field(..., ge=0.0, le=1.0, description="Numeric confidence 0-1")
    evidence: List[EvidenceItem] = Field(default_factory=list)
    contributing_factors: List[str] = Field(default_factory=list)
    ruled_out: List[str] = Field(default_factory=list, description="Hypotheses investigated and rejected")
    historical_incidents: List[str] = Field(default_factory=list, description="Similar past incident IDs")
    runbooks_referenced: List[str] = Field(default_factory=list)


class RemediationAction(BaseModel):
    """A proposed remediation action."""
    action_type: ActionType
    target: str = Field(..., description="e.g. order-service, payment-service")
    description: str
    risk_level: ActionRiskLevel
    requires_approval: bool = Field(..., description="True if human approval needed")
    estimated_impact: str = Field(..., description="Expected outcome")
    rollback_plan: str = Field(..., description="How to undo this action")
    parameters: dict = Field(default_factory=dict, description="Action-specific parameters")


class InvestigationResult(BaseModel):
    """Complete investigation result from the AI agent."""
    incident_id: str
    status: IncidentStatus
    slo_deviation: SLODeviation
    dependency_checks: List[DependencyCheck]
    rca: RCAResult
    proposed_actions: List[RemediationAction]
    auto_executable_actions: List[RemediationAction]
    pending_approval_actions: List[RemediationAction]
    investigation_summary: str
    tokens_used: int
    estimated_cost_usd: float


class ApprovalRequest(BaseModel):
    """Human approval request for a risky action."""
    incident_id: str
    action: RemediationAction
    requested_by: str = Field(default="ai-incident-agent")
    requested_at: str
    expires_at: str
    status: str = Field(default="pending")  # pending | approved | rejected | expired
    approver: Optional[str] = None
    decision_at: Optional[str] = None
    decision_reason: Optional[str] = None


class IncidentRecord(BaseModel):
    """Full incident record stored in the incident store."""
    incident_id: str
    title: str
    severity: IncidentSeverity
    status: IncidentStatus
    detected_at: str
    slo_deviation: SLODeviation
    investigation: Optional[InvestigationResult] = None
    approval_requests: List[ApprovalRequest] = Field(default_factory=list)
    executed_actions: List[RemediationAction] = Field(default_factory=list)
    verification_result: Optional[dict] = None
    final_rca: Optional[RCAResult] = None
    timeline: List[dict] = Field(default_factory=list)
    created_at: str
    updated_at: str
    closed_at: Optional[str] = None


class IncidentCreate(BaseModel):
    """Request to manually create or detect an incident."""
    title: str
    severity: IncidentSeverity = Field(default=IncidentSeverity.SEV3)
    slo_deviation: SLODeviation
    affected_services: List[str] = Field(default_factory=list)
