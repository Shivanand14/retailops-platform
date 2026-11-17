"""
RetailOps Platform - backend/incident_store.py

In-memory storage for incident records with timeline tracking.
In production, this would be backed by PostgreSQL or a dedicated incident DB.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Dict, List, Optional

from incident_models import (
    IncidentRecord,
    IncidentStatus,
    IncidentSeverity,
    ApprovalRequest,
    RemediationAction,
    InvestigationResult,
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class IncidentStore:
    """Thread-unsafe in-memory incident store. Suitable for demo."""

    def __init__(self) -> None:
        self._incidents: Dict[str, IncidentRecord] = {}
        self._approval_requests: Dict[str, ApprovalRequest] = {}

    # ------------------------------------------------------------------ #
    # Incident CRUD
    # ------------------------------------------------------------------ #
    def create_incident(
        self,
        incident_id: str,
        title: str,
        severity: IncidentSeverity,
        slo_deviation: dict,
    ) -> IncidentRecord:
        now = _now()
        record = IncidentRecord(
            incident_id=incident_id,
            title=title,
            severity=severity,
            status=IncidentStatus.DETECTED,
            detected_at=now,
            slo_deviation=slo_deviation,
            timeline=[
                {
                    "timestamp": now,
                    "event": "incident_detected",
                    "description": f"SLO deviation detected: {title}",
                    "actor": "observability-platform",
                }
            ],
            created_at=now,
            updated_at=now,
        )
        self._incidents[incident_id] = record
        return record

    def get_incident(self, incident_id: str) -> Optional[IncidentRecord]:
        return self._incidents.get(incident_id)

    def list_incidents(self, status: Optional[IncidentStatus] = None) -> List[IncidentRecord]:
        incidents = list(self._incidents.values())
        if status:
            incidents = [i for i in incidents if i.status == status]
        return sorted(incidents, key=lambda i: i.created_at, reverse=True)

    def update_status(self, incident_id: str, status: IncidentStatus) -> Optional[IncidentRecord]:
        record = self._incidents.get(incident_id)
        if not record:
            return None
        record.status = status
        record.updated_at = _now()
        record.timeline.append({
            "timestamp": record.updated_at,
            "event": "status_changed",
            "description": f"Status changed to {status.value}",
            "actor": "ai-incident-agent",
        })
        self._incidents[incident_id] = record
        return record

    def add_timeline_event(
        self,
        incident_id: str,
        event: str,
        description: str,
        actor: str = "ai-incident-agent",
    ) -> Optional[IncidentRecord]:
        record = self._incidents.get(incident_id)
        if not record:
            return None
        record.timeline.append({
            "timestamp": _now(),
            "event": event,
            "description": description,
            "actor": actor,
        })
        record.updated_at = _now()
        self._incidents[incident_id] = record
        return record

    def save_investigation(
        self,
        incident_id: str,
        investigation: InvestigationResult,
    ) -> Optional[IncidentRecord]:
        record = self._incidents.get(incident_id)
        if not record:
            return None
        record.investigation = investigation
        record.status = investigation.status
        record.updated_at = _now()
        record.timeline.append({
            "timestamp": record.updated_at,
            "event": "investigation_completed",
            "description": f"RCA: {investigation.rca.probable_root_cause[:100]}...",
            "actor": "ai-incident-agent",
        })
        self._incidents[incident_id] = record
        return record

    def save_final_rca(
        self,
        incident_id: str,
        rca_result: dict,
    ) -> Optional[IncidentRecord]:
        record = self._incidents.get(incident_id)
        if not record:
            return None
        record.final_rca = rca_result
        record.updated_at = _now()
        self._incidents[incident_id] = record
        return record

    # ------------------------------------------------------------------ #
    # Approval Requests
    # ------------------------------------------------------------------ #
    def create_approval_request(self, request: ApprovalRequest) -> ApprovalRequest:
        self._approval_requests[request.incident_id + ":" + request.action.action_type.value] = request
        return request

    def get_approval_request(
        self,
        incident_id: str,
        action_type: str,
    ) -> Optional[ApprovalRequest]:
        return self._approval_requests.get(f"{incident_id}:{action_type}")

    def list_pending_approvals(self) -> List[ApprovalRequest]:
        now = _now()
        return [
            r for r in self._approval_requests.values()
            if r.status == "pending" and r.expires_at > now
        ]

    def approve_action(
        self,
        incident_id: str,
        action_type: str,
        approver: str,
        reason: str,
    ) -> Optional[ApprovalRequest]:
        key = f"{incident_id}:{action_type}"
        request = self._approval_requests.get(key)
        if not request:
            return None
        request.status = "approved"
        request.approver = approver
        request.decision_at = _now()
        request.decision_reason = reason
        self._approval_requests[key] = request
        return request

    def reject_action(
        self,
        incident_id: str,
        action_type: str,
        approver: str,
        reason: str,
    ) -> Optional[ApprovalRequest]:
        key = f"{incident_id}:{action_type}"
        request = self._approval_requests.get(key)
        if not request:
            return None
        request.status = "rejected"
        request.approver = approver
        request.decision_at = _now()
        request.decision_reason = reason
        self._approval_requests[key] = request
        return request

    # ------------------------------------------------------------------ #
    # Executed Actions
    # ------------------------------------------------------------------ #
    def record_executed_action(
        self,
        incident_id: str,
        action: RemediationAction,
        result: dict,
    ) -> Optional[IncidentRecord]:
        record = self._incidents.get(incident_id)
        if not record:
            return None
        record.executed_actions.append(action)
        record.status = IncidentStatus.REMEDIATING
        record.updated_at = _now()
        record.timeline.append({
            "timestamp": record.updated_at,
            "event": "action_executed",
            "description": f"{action.action_type.value} on {action.target}: {result.get('status', 'unknown')}",
            "actor": "ai-incident-agent",
        })
        self._incidents[incident_id] = record
        return record

    def save_verification(
        self,
        incident_id: str,
        verification_result: dict,
    ) -> Optional[IncidentRecord]:
        record = self._incidents.get(incident_id)
        if not record:
            return None
        record.verification_result = verification_result
        record.status = IncidentStatus.RESOLVED if verification_result.get("slo_met") else IncidentStatus.REMEDIATING
        record.updated_at = _now()
        if record.status == IncidentStatus.RESOLVED:
            record.closed_at = _now()
            record.timeline.append({
                "timestamp": record.updated_at,
                "event": "incident_resolved",
                "description": "SLO verified - incident resolved",
                "actor": "ai-incident-agent",
            })
        else:
            record.timeline.append({
                "timestamp": record.updated_at,
                "event": "verification_failed",
                "description": "SLO not met after remediation",
                "actor": "ai-incident-agent",
            })
        self._incidents[incident_id] = record
        return record

    def close_incident(self, incident_id: str) -> Optional[IncidentRecord]:
        record = self._incidents.get(incident_id)
        if not record:
            return None
        record.status = IncidentStatus.CLOSED
        record.updated_at = _now()
        record.closed_at = _now()
        record.timeline.append({
            "timestamp": record.updated_at,
            "event": "incident_closed",
            "description": "Incident closed",
            "actor": "ai-incident-agent",
        })
        self._incidents[incident_id] = record
        return record


# --------------------------------------------------------------------------- #
# Singleton instance
# --------------------------------------------------------------------------- #
incident_store = IncidentStore()


# --------------------------------------------------------------------------- #
# Seed demo incident
# --------------------------------------------------------------------------- #
def seed_demo_incident() -> None:
    """Seed a demo incident so the dashboard is immediately meaningful."""
    if "INC-2026-1117-001" in incident_store._incidents:
        return

    incident_store.create_incident(
        incident_id="INC-2026-1117-001",
        title="Order Service Latency Degradation",
        severity=IncidentSeverity.SEV2,
        slo_deviation={
            "metric_name": "http_request_duration_seconds",
            "current_value": 0.45,
            "slo_threshold": 0.20,
            "deviation_percent": 125.0,
            "detection_timestamp": _now(),
            "source": "prometheus",
        },
    )
    incident_store.add_timeline_event(
        "INC-2026-1117-001",
        "slo_breach_detected",
        "p95 latency exceeded 200ms SLO threshold (observed 450ms)",
        "prometheus-alertmanager",
    )


# Seed on import
seed_demo_incident()
