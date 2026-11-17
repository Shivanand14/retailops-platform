"""
RetailOps Platform - backend/main.py

FastAPI gateway for the AI-Assisted Incident Investigation Workflow.

Endpoints:
  POST /incidents/detect              - Create incident from SLO deviation
  POST /incidents/{id}/investigate    - Run AI investigation (metrics, logs, traces, RCA)
  POST /incidents/{id}/execute-safe   - Auto-execute SAFE remediation actions
  POST /incidents/{id}/approve        - Human approval for RISKY action
  POST /incidents/{id}/reject         - Human rejection for RISKY action
  POST /incidents/{id}/verify         - Verify remediation against SLO
  GET  /incidents                     - List all incidents
  GET  /incidents/{id}                - Get incident details
  GET  /incidents/{id}/timeline       - Get incident timeline
  GET  /approvals/pending             - List pending human approvals
  GET  /health                        - Health check
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from incident_models import (
    IncidentSeverity,
    IncidentStatus,
    SLODeviation,
    IncidentCreate,
    ApprovalRequest,
)
from incident_store import incident_store, IncidentStatus as StoreStatus
from incident_agent import incident_agent, IncidentInvestigationAgent

app = FastAPI(
    title="RetailOps Platform - Incident Investigation API",
    description="AI-assisted incident investigation with human-in-the-loop safety controls",
    version="1.0.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# --------------------------------------------------------------------------- #
# Request / Response Schemas
# --------------------------------------------------------------------------- #
class DetectRequest(BaseModel):
    title: str
    severity: IncidentSeverity = IncidentSeverity.SEV3
    metric_name: str
    current_value: float
    slo_threshold: float
    affected_services: list[str] = []


class InvestigateRequest(BaseModel):
    affected_services: list[str] = []


class ExecuteSafeRequest(BaseModel):
    pass


class ApproveRequest(BaseModel):
    approver: str
    reason: str


class RejectRequest(BaseModel):
    approver: str
    reason: str


class VerifyRequest(BaseModel):
    service: str
    slo_threshold: float = 0.20


# --------------------------------------------------------------------------- #
# Routes
# --------------------------------------------------------------------------- #
@app.get("/", tags=["general"])
def root():
    return {
        "service": "RetailOps Incident Investigation API",
        "status": "ok",
        "docs": "/docs",
        "health": "/health",
    }


@app.get("/health", tags=["general"])
def health():
    return {"status": "healthy", "incidents": len(incident_store._incidents)}


@app.post("/incidents/detect", tags=["incidents"])
def detect_incident(payload: DetectRequest):
    """
    Detect a new incident from an SLO deviation.
    This is the entry point - observability platform calls this when SLO is breached.
    """
    slo_dev = SLODeviation(
        metric_name=payload.metric_name,
        current_value=payload.current_value,
        slo_threshold=payload.slo_threshold,
        deviation_percent=round(
            abs(payload.current_value - payload.slo_threshold) / payload.slo_threshold * 100, 2
        ),
        detection_timestamp=__import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat(),
        source="prometheus",
    )

    incident_id = incident_agent.detect_incident(
        title=payload.title,
        severity=payload.severity,
        slo_deviation=slo_dev,
        affected_services=payload.affected_services,
    )

    return {
        "incident_id": incident_id,
        "status": "detected",
        "message": "Incident created. Call /investigate to start AI investigation.",
    }


@app.post("/incidents/{incident_id}/investigate", tags=["incidents"])
def investigate_incident(incident_id: str, payload: InvestigateRequest):
    """
    Run the AI investigation: collect metrics, logs, traces, correlate dependencies,
    produce RCA with confidence, and propose remediation actions.
    """
    try:
        result = incident_agent.investigate(
            incident_id=incident_id,
            affected_services=payload.affected_services,
        )
        return result.model_dump()
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.post("/incidents/{incident_id}/execute-safe", tags=["incidents"])
def execute_safe_actions(incident_id: str, payload: ExecuteSafeRequest):
    """
    Auto-execute all SAFE remediation actions.
    RISKY actions are NOT executed here - they require human approval.
    """
    try:
        results = incident_agent.execute_safe_actions(incident_id)
        return {
            "incident_id": incident_id,
            "actions_executed": len(results),
            "results": results,
            "message": "SAFE actions executed. RISKY actions await human approval.",
        }
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.post("/incidents/{incident_id}/approve", tags=["incidents"])
def approve_action(incident_id: str, payload: ApproveRequest):
    """
    Human approves a RISKY remediation action.
    Required before the AI can execute risky actions (e.g. rollback).
    """
    # Find the pending approval for this incident
    pending = incident_store.list_pending_approvals()
    matching = [r for r in pending if r.incident_id == incident_id and r.status == "pending"]

    if not matching:
        raise HTTPException(status_code=404, detail="No pending approval found for this incident")

    # Approve the first pending action (in production, specify action_type)
    request = matching[0]
    updated = incident_store.approve_action(
        incident_id=incident_id,
        action_type=request.action.action_type.value,
        approver=payload.approver,
        reason=payload.reason,
    )

    if not updated:
        raise HTTPException(status_code=404, detail="Approval request not found")

    return {
        "incident_id": incident_id,
        "action": request.action.action_type.value,
        "target": request.action.target,
        "status": "approved",
        "approver": payload.approver,
        "reason": payload.reason,
        "message": "Action approved. AI can now execute this action.",
    }


@app.post("/incidents/{incident_id}/reject", tags=["incidents"])
def reject_action(incident_id: str, payload: RejectRequest):
    """Human rejects a RISKY remediation action."""
    pending = incident_store.list_pending_approvals()
    matching = [r for r in pending if r.incident_id == incident_id and r.status == "pending"]

    if not matching:
        raise HTTPException(status_code=404, detail="No pending approval found for this incident")

    request = matching[0]
    updated = incident_store.reject_action(
        incident_id=incident_id,
        action_type=request.action.action_type.value,
        approver=payload.approver,
        reason=payload.reason,
    )

    if not updated:
        raise HTTPException(status_code=404, detail="Approval request not found")

    return {
        "incident_id": incident_id,
        "action": request.action.action_type.value,
        "status": "rejected",
        "approver": payload.approver,
        "reason": payload.reason,
    }


@app.post("/incidents/{incident_id}/verify", tags=["incidents"])
def verify_remediation(incident_id: str, payload: VerifyRequest):
    """
    Verify service health against SLO after remediation.
    If SLO is met, incident is marked RESOLVED.
    """
    try:
        result = incident_agent.verify_remediation(
            incident_id=incident_id,
            service=payload.service,
            slo_threshold=payload.slo_threshold,
        )
        return result
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.get("/incidents", tags=["incidents"])
def list_incidents():
    """List all incidents (newest first)."""
    incidents = incident_store.list_incidents()
    return {
        "total": len(incidents),
        "incidents": [i.model_dump() for i in incidents],
    }


@app.get("/incidents/{incident_id}", tags=["incidents"])
def get_incident(incident_id: str):
    """Get a single incident by ID."""
    record = incident_store.get_incident(incident_id)
    if not record:
        raise HTTPException(status_code=404, detail=f"Incident {incident_id} not found")
    return record.model_dump()


@app.get("/incidents/{incident_id}/timeline", tags=["incidents"])
def get_incident_timeline(incident_id: str):
    """Get the full incident timeline (audit trail)."""
    record = incident_store.get_incident(incident_id)
    if not record:
        raise HTTPException(status_code=404, detail=f"Incident {incident_id} not found")
    return {
        "incident_id": incident_id,
        "timeline": record.timeline,
    }


@app.get("/approvals/pending", tags=["approvals"])
def list_pending_approvals():
    """List all pending human approval requests."""
    pending = incident_store.list_pending_approvals()
    return {
        "total": len(pending),
        "approvals": [r.model_dump() for r in pending],
    }


@app.post("/incidents/{incident_id}/close", tags=["incidents"])
def close_incident(incident_id: str):
    """Manually close a resolved incident."""
    record = incident_store.close_incident(incident_id)
    if not record:
        raise HTTPException(status_code=404, detail=f"Incident {incident_id} not found")
    return {
        "incident_id": incident_id,
        "status": "closed",
        "message": "Incident closed",
    }
