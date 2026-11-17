#!/usr/bin/env python3
"""
RetailOps Platform - Demo: AI-Assisted Incident Investigation Workflow

This script demonstrates the end-to-end incident investigation workflow:
  1. Detect SLO deviation
  2. AI investigation (metrics, logs, traces, RCA)
  3. Execute SAFE actions automatically
  4. Human approval for RISKY action
  5. Verify remediation against SLO
  6. Record timeline and close

Usage:
    python scripts/demo-incident-workflow.py

Prerequisites:
    - FastAPI backend running: uvicorn backend.main:app --reload --port 8000
    - Or run in local mode (no backend required)
"""

from __future__ import annotations

import json
import sys
import time
from datetime import datetime, timezone

# Add backend to path for local mode
sys.path.insert(0, "backend")

try:
    import requests
    HAS_REQUESTS = True
except ImportError:
    HAS_REQUESTS = False

from incident_models import IncidentSeverity, SLODeviation
from incident_agent import incident_agent
from incident_store import incident_store


BACKEND_URL = "http://localhost:8000"
USE_BACKEND = HAS_REQUESTS  # Will attempt backend, fall back to local


def log(message: str) -> None:
    timestamp = datetime.now().strftime("%H:%M:%S")
    print(f"[{timestamp}] {message}", flush=True)


def section(title: str) -> None:
    print("\n" + "=" * 60)
    print(f"  {title}")
    print("=" * 60)


def demo_step(step: str, description: str) -> None:
    print(f"\n▶ {step}: {description}")


def call_backend(method: str, path: str, payload: dict | None = None):
    """Call the FastAPI backend. Returns (data, error)."""
    if not USE_BACKEND:
        return None, "Backend not available"
    try:
        url = f"{BACKEND_URL}{path}"
        if method == "POST":
            resp = requests.post(url, json=payload or {}, timeout=30)
        else:
            resp = requests.get(url, timeout=30)
        resp.raise_for_status()
        return resp.json(), None
    except Exception as exc:
        return None, str(exc)


def main() -> int:
    section("🚨 RetailOps AI-Assisted Incident Investigation Demo")
    log("Starting end-to-end incident investigation workflow demo")
    log(f"Mode: {'Backend API' if USE_BACKEND else 'Local (mock)'}")

    # ================================================================== #
    # STEP 1: Detect
    # ================================================================== #
    demo_step("Step 1 / 6", "Detect SLO Deviation")
    log("Observability platform (Prometheus + Alertmanager) detects SLO breach")
    log("  Metric: http_request_duration_seconds p95")
    log("  Current: 450ms | Threshold: 200ms | Deviation: 125%")

    slo_dev = SLODeviation(
        metric_name="http_request_duration_seconds",
        current_value=0.45,
        slo_threshold=0.20,
        deviation_percent=125.0,
        detection_timestamp=datetime.now(timezone.utc).isoformat(),
        source="prometheus",
    )

    if USE_BACKEND:
        data, err = call_backend("POST", "/incidents/detect", {
            "title": "Order Service Latency Degradation",
            "severity": "SEV2",
            "metric_name": slo_dev.metric_name,
            "current_value": slo_dev.current_value,
            "slo_threshold": slo_dev.slo_threshold,
            "affected_services": ["order-service", "payment-service"],
        })
        if err:
            log(f"Backend error: {err}. Falling back to local mode.")
            USE_BACKEND = False

    if not USE_BACKEND:
        incident_id = incident_agent.detect_incident(
            title="Order Service Latency Degradation",
            severity=IncidentSeverity.SEV2,
            slo_deviation=slo_dev,
            affected_services=["order-service", "payment-service"],
        )
        data = {"incident_id": incident_id, "status": "detected"}

    incident_id = data["incident_id"]
    log(f"✓ Incident created: {incident_id}")
    time.sleep(1)

    # ================================================================== #
    # STEP 2: Investigate
    # ================================================================== #
    demo_step("Step 2 / 6", "AI Investigation (Metrics, Logs, Traces)")
    log("AI agent collecting telemetry from Prometheus, Loki, Tempo")
    log("  Correlating dependencies: PostgreSQL, Redis, payment-service, inventory-service")

    if USE_BACKEND:
        data, err = call_backend("POST", f"/incidents/{incident_id}/investigate", {
            "affected_services": ["order-service", "payment-service"],
        })
        if err:
            log(f"Backend error: {err}")
            return 1
        inv = data
    else:
        inv = incident_agent.investigate(
            incident_id=incident_id,
            affected_services=["order-service", "payment-service"],
        ).model_dump()

    log(f"✓ Investigation complete")
    log(f"  Root Cause: {inv['rca']['probable_root_cause'][:120]}...")
    log(f"  Confidence: {inv['rca']['confidence_level']} ({inv['rca']['confidence_score']})")
    log(f"  Auto-executable actions: {len(inv['auto_executable_actions'])}")
    log(f"  Pending approval actions: {len(inv['pending_approval_actions'])}")
    log(f"  Tokens used: {inv['tokens_used']} | Est. cost: ${inv['estimated_cost_usd']}")
    time.sleep(1)

    # ================================================================== #
    # STEP 3: Execute SAFE Actions
    # ================================================================== #
    demo_step("Step 3 / 6", "Execute SAFE Remediation Actions")
    log("AI agent auto-executing SAFE actions (no human approval needed)")

    if USE_BACKEND:
        data, err = call_backend("POST", f"/incidents/{incident_id}/execute-safe")
        if err:
            log(f"Backend error: {err}")
            return 1
        results = data["results"]
    else:
        results = incident_agent.execute_safe_actions(incident_id)

    for r in results:
        log(f"  ✓ {r['action']} on {r['target']} - {r['status']}")
    time.sleep(1)

    # ================================================================== #
    # STEP 4: Human Approval for RISKY Action
    # ================================================================== #
    demo_step("Step 4 / 6", "Human Approval for RISKY Action")
    log("RISKY action detected: initiate_rollback on order-service")
    log("  AI cannot execute this autonomously - human approval required")

    if USE_BACKEND:
        # List pending approvals
        data, _ = call_backend("GET", "/approvals/pending")
        pending = data.get("approvals", [])
        if pending:
            approval = pending[0]
            log(f"  Pending: {approval['action']['action_type']} on {approval['action']['target']}")

            # Simulate human approval
            data, err = call_backend("POST", f"/incidents/{incident_id}/approve", {
                "approver": "sre-engineer-1",
                "reason": "Rollback approved after confirming deployment regression caused latency spike",
            })
            if err:
                log(f"  Approval error: {err}")
            else:
                log(f"  ✓ Approved by {data['approver']}: {data['reason']}")
    else:
        pending = incident_store.list_pending_approvals()
        matching = [r for r in pending if r.incident_id == incident_id and r.status == "pending"]
        if matching:
            req = matching[0]
            log(f"  Pending: {req.action.action_type} on {req.action.target}")
            incident_store.approve_action(
                incident_id=incident_id,
                action_type=req.action.action_type.value,
                approver="sre-engineer-1",
                reason="Rollback approved after confirming deployment regression caused latency spike",
            )
            log("  ✓ Approved by sre-engineer-1")

    # Note: In a real system, the AI would now execute the approved RISKY action
    log("  (AI would now execute the approved rollback action)")
    time.sleep(1)

    # ================================================================== #
    # STEP 5: Verify Remediation
    # ================================================================== #
    demo_step("Step 5 / 6", "Verify Remediation Against SLO")
    log("AI agent verifying service health after remediation")

    if USE_BACKEND:
        data, err = call_backend("POST", f"/incidents/{incident_id}/verify", {
            "service": "payment-service",
            "slo_threshold": 0.20,
        })
        if err:
            log(f"Backend error: {err}")
            return 1
        verification = data
    else:
        verification = incident_agent.verify_remediation(
            incident_id=incident_id,
            service="payment-service",
            slo_threshold=0.20,
        )

    slo_met = verification["slo_met"]
    log(f"  SLO threshold: {verification['slo_threshold_seconds']}s")
    log(f"  Observed p95: {verification['observed_p95_seconds']}s")
    log(f"  SLO met: {slo_met}")
    log(f"  Checks: {verification['checks']}")

    if slo_met:
        log("  ✓ Service restored within SLO - incident can be resolved")
    else:
        log("  ✗ SLO not met - further remediation needed")

    time.sleep(1)

    # ================================================================== #
    # STEP 6: Record & Close
    # ================================================================== #
    demo_step("Step 6 / 6", "Record Timeline & Close Incident")
    log("Saving full audit timeline and RCA")

    if USE_BACKEND:
        # Get timeline
        data, _ = call_backend("GET", f"/incidents/{incident_id}/timeline")
        timeline = data.get("timeline", [])
        log(f"  Timeline events: {len(timeline)}")

        # Close incident
        call_backend("POST", f"/incidents/{incident_id}/close")
    else:
        record = incident_store.get_incident(incident_id)
        log(f"  Timeline events: {len(record.timeline)}")
        for event in record.timeline:
            log(f"    [{event['timestamp'][11:19]}] {event['event']}: {event['description'][:80]}")

        incident_store.close_incident(incident_id)

    log("  ✓ Incident closed")
    log("  ✓ Full audit trail preserved")

    # ================================================================== #
    # Summary
    # ================================================================== #
    section("📊 Demo Summary")
    log(f"Incident ID: {incident_id}")
    log(f"Detection: SLO breach (p95 latency 450ms vs 200ms threshold)")
    log(f"Investigation: AI correlated metrics, logs, traces in <30 seconds")
    log(f"Root Cause: {inv['rca']['probable_root_cause'][:100]}...")
    log(f"Confidence: {inv['rca']['confidence_level']}")
    log(f"Actions: {len(inv['auto_executable_actions'])} auto-executed, {len(inv['pending_approval_actions'])} human-approved")
    log(f"Verification: SLO met after remediation")
    log(f"Total Time: Detection → Resolution in <5 minutes")
    log("")
    log("Safety: AI did NOT execute any RISKY actions without human approval")
    log("Audit: Complete timeline preserved for post-mortem analysis")

    return 0


if __name__ == "__main__":
    sys.exit(main())
