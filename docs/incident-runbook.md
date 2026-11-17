# 🚨 SRE Runbook: AI-Assisted Incident Investigation

**Author:** Shivanand Sanglage  
**System:** RetailOps Platform  
**Workflow:** AI-Assisted Incident Investigation with Human-in-the-Loop Safety

---

## Overview

This runbook describes the AI-assisted incident investigation workflow for the RetailOps Platform. The workflow reduces detection and investigation time while ensuring AI cannot make uncontrolled production changes.

### Safety Principles

| Principle | Implementation |
|-----------|---------------|
| **Human-in-the-loop** | RISKY actions (rollback, circuit breaker) require explicit human approval |
| **No uncontrolled changes** | AI cannot execute RISKY actions autonomously |
| **Full audit trail** | Every action, approval, and verification is logged with timestamps |
| **SLO verification** | Post-remediation health check against original SLO threshold |
| **Approval expiry** | Pending approvals expire after 4 hours |

---

## Workflow Stages

```
┌─────────┐    ┌──────────────┐    ┌─────────────┐    ┌─────────────────┐
│ DETECT  │───▶│ INVESTIGATE  │───▶│    RCA      │───▶│   REMEDIATE     │
│ SLO     │    │ Metrics/Logs │    │ Root Cause  │    │ SAFE=auto       │
│ Breach  │    │ Traces       │    │ + Confidence│    │ RISKY=approve   │
└─────────┘    └──────────────┘    └─────────────┘    └────────┬────────┘
                                                                │
                                                                ▼
                                                       ┌─────────────────┐
                                                       │   VERIFY        │
                                                       │ SLO Check       │
                                                       └────────┬────────┘
                                                                │
                                                                ▼
                                                       ┌─────────────────┐
                                                       │   RECORD        │
                                                       │ Timeline + RCA  │
                                                       └─────────────────┘
```

---

## Stage 1: Detect

**Trigger:** Observability platform (Prometheus + Alertmanager) detects SLO deviation.

**API Call:**
```bash
curl -X POST http://localhost:8000/incidents/detect \
  -H "Content-Type: application/json" \
  -d '{
    "title": "Order Service Latency Degradation",
    "severity": "SEV2",
    "metric_name": "http_request_duration_seconds",
    "current_value": 0.45,
    "slo_threshold": 0.20,
    "affected_services": ["order-service", "payment-service"]
  }'
```

**Response:**
```json
{
  "incident_id": "INC-2026-1117-001",
  "status": "detected",
  "message": "Incident created. Call /investigate to start AI investigation."
}
```

---

## Stage 2: Investigate

**AI Agent Actions:**
1. Collects metrics from Prometheus (latency, error rate, CPU, memory)
2. Collects logs from Loki (error patterns, connection issues)
3. Collects traces from Tempo (distributed trace bottlenecks)
4. Checks dependencies (PostgreSQL, Redis, downstream APIs, K8s API)

**API Call:**
```bash
curl -X POST http://localhost:8000/incidents/INC-2026-1117-001/investigate \
  -H "Content-Type: application/json" \
  -d '{
    "affected_services": ["order-service", "payment-service"]
  }'
```

**Sample Response:**
```json
{
  "incident_id": "INC-2026-1117-001",
  "status": "rca_pending",
  "rca": {
    "probable_root_cause": "Degraded dependency: payment-service showing degraded status with 890ms latency and 4.2% error rate.",
    "confidence_level": "High",
    "confidence_score": 0.85,
    "evidence": [...],
    "contributing_factors": [...]
  },
  "auto_executable_actions": [
    {"action_type": "restart_replica", "target": "payment-service", "requires_approval": false},
    {"action_type": "scale_deployment", "target": "payment-service", "requires_approval": false}
  ],
  "pending_approval_actions": [
    {"action_type": "initiate_rollback", "target": "order-service", "requires_approval": true}
  ]
}
```

---

## Stage 3: Remediate

### SAFE Actions (Auto-Executed)
These execute immediately without human approval:

```bash
curl -X POST http://localhost:8000/incidents/INC-2026-1117-001/execute-safe \
  -H "Content-Type: application/json" \
  -d '{}'
```

**Actions:** restart_replica, scale_deployment, clear_cache

### RISKY Actions (Require Human Approval)
These require explicit human approval before execution:

```bash
# 1. View pending approvals
curl http://localhost:8000/approvals/pending

# 2. Approve the rollback action
curl -X POST http://localhost:8000/incidents/INC-2026-1117-001/approve \
  -H "Content-Type: application/json" \
  -d '{
    "approver": "sre-engineer-1",
    "reason": "Payment service degradation persists after restart; rollback to previous stable version approved"
  }'

# 3. Or reject
curl -X POST http://localhost:8000/incidents/INC-2026-1117-001/reject \
  -H "Content-Type: application/json" \
  -d '{
    "approver": "sre-engineer-1",
    "reason": "Rollback too risky during peak traffic; will monitor instead"
  }'
```

**RISKY Actions:** initiate_rollback, circuit_breaker_open

---

## Stage 4: Verify

**API Call:**
```bash
curl -X POST http://localhost:8000/incidents/INC-2026-1117-001/verify \
  -H "Content-Type: application/json" \
  -d '{
    "service": "payment-service",
    "slo_threshold": 0.20
  }'
```

**Response:**
```json
{
  "service": "payment-service",
  "slo_threshold_seconds": 0.20,
  "observed_p95_seconds": 0.142,
  "slo_met": true,
  "checks": {
    "latency": "pass",
    "error_rate": "pass",
    "pod_health": "pass"
  }
}
```

If `slo_met: true`, incident status changes to `RESOLVED`.

---

## Stage 5: Record & Close

**View Full Timeline (Audit Trail):**
```bash
curl http://localhost:8000/incidents/INC-2026-1117-001/timeline
```

**Sample Timeline:**
```json
{
  "incident_id": "INC-2026-1117-001",
  "timeline": [
    {"timestamp": "2026-11-17T10:15:00Z", "event": "incident_detected", "actor": "observability-platform"},
    {"timestamp": "2026-11-17T10:15:05Z", "event": "investigation_started", "actor": "ai-incident-agent"},
    {"timestamp": "2026-11-17T10:15:10Z", "event": "telemetry_collected", "actor": "ai-incident-agent"},
    {"timestamp": "2026-11-17T10:15:12Z", "event": "rca_completed", "actor": "ai-incident-agent"},
    {"timestamp": "2026-11-17T10:15:13Z", "event": "approval_requested", "actor": "ai-incident-agent"},
    {"timestamp": "2026-11-17T10:16:00Z", "event": "action_executing", "actor": "ai-incident-agent"},
    {"timestamp": "2026-11-17T10:16:02Z", "event": "action_completed", "actor": "ai-incident-agent"},
    {"timestamp": "2026-11-17T10:16:30Z", "event": "approval_approved", "actor": "sre-engineer-1"},
    {"timestamp": "2026-11-17T10:16:35Z", "event": "verification_completed", "actor": "ai-incident-agent"},
    {"timestamp": "2026-11-17T10:16:35Z", "event": "incident_resolved", "actor": "ai-incident-agent"}
  ]
}
```

**Close Incident:**
```bash
curl -X POST http://localhost:8000/incidents/INC-2026-1117-001/close
```

---

## Action Classification

| Action Type | Risk Level | Auto-Execute | Human Approval Required |
|-------------|-----------|--------------|------------------------|
| restart_replica | SAFE | ✅ Yes | ❌ No |
| scale_deployment | SAFE | ✅ Yes | ❌ No |
| clear_cache | SAFE | ✅ Yes | ❌ No |
| initiate_rollback | RISKY | ❌ No | ✅ Yes |
| circuit_breaker_open | RISKY | ❌ No | ✅ Yes |
| circuit_breaker_close | RISKY | ❌ No | ✅ Yes |

---

## Safety Guardrails

1. **AI cannot execute RISKY actions** — The `/execute-safe` endpoint only processes `requires_approval: false` actions.
2. **Approval expiry** — Pending approvals expire after 4 hours to prevent stale authorizations.
3. **Full audit trail** — Every state change, action, approval, and verification is recorded with timestamps and actor attribution.
4. **SLO verification gate** — Incident is not marked resolved until post-remediation health check passes.
5. **Rollback plan required** — Every proposed action must include a rollback plan.

---

## Metrics & KPIs

| KPI | Target | Measurement |
|-----|--------|-------------|
| Mean Time to Detect (MTTD) | < 2 min | Alert trigger → Incident created |
| Mean Time to Investigate (MTTI) | < 5 min | Incident created → RCA complete |
| Mean Time to Remediate (MTTR) | < 15 min | RCA complete → SLO verified |
| False Positive Rate | < 5% | Incidents closed without remediation |
| Auto-remediation Rate | > 70% | Actions executed without human approval |

---

## Files

- `backend/incident_models.py` — Pydantic schemas (Incident, RCA, Action, Approval)
- `backend/incident_store.py` — In-memory incident storage with timeline
- `backend/incident_agent.py` — AI investigation agent with safety controls
- `backend/main.py` — FastAPI endpoints for the incident workflow
- `docs/architecture.mmd` — System architecture diagram
- `docs/ci-cd-workflow.mmd` — CI/CD pipeline diagram
- `docs/auto-reflow-workflow.mmd` — Auto-reflow agent workflow
