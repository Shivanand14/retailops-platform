"""
RetailOps Platform - backend/incident_agent.py

AI-Assisted Incident Investigation Agent with Human-in-the-Loop Safety.

Workflow:
  1. Detect   - SLO deviation from observability platform
  2. Investigate - Collect metrics, logs, traces; correlate timeline
  3. Correlate - Check dependencies (DB, downstream APIs, CPU/memory)
  4. RCA      - Retrieve historical incidents/runbooks; produce root cause + confidence
  5. Remediate - Propose actions (SAFE=auto, RISKY=needs approval)
  6. Verify   - Verify service health against SLO after execution
  7. Record   - Save incident timeline, actions, RCA

Safety: RISKY actions require explicit human approval before execution.
AI cannot make uncontrolled production changes.
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timezone, timedelta
from typing import Any, Dict, List, Optional

from dotenv import load_dotenv
from pydantic import BaseModel

from incident_models import (
    IncidentSeverity,
    IncidentStatus,
    ActionType,
    ActionRiskLevel,
    TelemetrySource,
    SLODeviation,
    DependencyCheck,
    EvidenceItem,
    RCAResult,
    RemediationAction,
    InvestigationResult,
    ApprovalRequest,
)
from incident_store import incident_store, _now

# --------------------------------------------------------------------------- #
# Environment
# --------------------------------------------------------------------------- #
load_dotenv()

GOOGLE_API_KEY = os.getenv("GOOGLE_GENAI_API_KEY", "").strip() if (os := __import__("os")) else ""
LLM_MODEL = os.getenv("LLM_MODEL", "gemini-1.5-flash").strip() if "os" in dir() else "gemini-1.5-flash"

_PLACEHOLDER_KEYS = {"", "your_gemini_api_key_here", "sk-or-v1-...", "your_api_key_here"}
_HAS_GENAI = bool(GOOGLE_API_KEY) and GOOGLE_API_KEY not in _PLACEHOLDER_KEYS

_genai_client: Any = None


def _get_genai_client() -> Any:
    global _genai_client
    if _genai_client is None and _HAS_GENAI:
        try:
            from google import genai  # type: ignore
            _genai_client = genai.Client(api_key=GOOGLE_API_KEY)
        except Exception:
            _genai_client = False
    return _genai_client


# --------------------------------------------------------------------------- #
# Token / cost estimation
# --------------------------------------------------------------------------- #
def estimate_tokens(text: str) -> int:
    return max(1, len(text) // 4)


def estimate_cost(input_tokens: int, output_tokens: int) -> float:
    input_cost = (input_tokens / 1_000_000) * 0.075
    output_cost = (output_tokens / 1_000_000) * 0.30
    return round(input_cost + output_cost, 6)


# --------------------------------------------------------------------------- #
# Mock Telemetry Collectors (Prometheus, Loki, Tempo, Kubernetes)
# --------------------------------------------------------------------------- #
def collect_metrics(service: str, time_window_minutes: int = 30) -> dict:
    """Mock: Query Prometheus for service metrics."""
    return {
        "source": "prometheus",
        "service": service,
        "time_window_minutes": time_window_minutes,
        "metrics": {
            "http_request_duration_seconds": {
                "p50": 0.08,
                "p95": 0.45,
                "p99": 0.72,
                "unit": "seconds",
            },
            "http_requests_total": {
                "rate_per_second": 45.2,
                "error_rate_percent": 3.8,
            },
            "cpu_utilization_percent": 78.5,
            "memory_utilization_percent": 82.1,
            "pod_restart_count": 2,
        },
    }


def collect_logs(service: str, time_window_minutes: int = 30) -> dict:
    """Mock: Query Loki for service logs."""
    return {
        "source": "loki",
        "service": service,
        "time_window_minutes": time_window_minutes,
        "log_count": 1247,
        "error_logs": 89,
        "recent_errors": [
            "connection refused to postgresql:5432",
            "upstream connect error on payment-service",
            "context deadline exceeded",
        ],
        "patterns": [
            {"pattern": "connection refused", "count": 34, "first_seen": "10:15:22"},
            {"pattern": "deadline exceeded", "count": 28, "first_seen": "10:18:45"},
        ],
    }


def collect_traces(service: str, time_window_minutes: int = 30) -> dict:
    """Mock: Query Tempo for distributed traces."""
    return {
        "source": "tempo",
        "service": service,
        "time_window_minutes": time_window_minutes,
        "trace_count": 542,
        "avg_trace_duration_ms": 380,
        "slow_traces": [
            {
                "trace_id": "trace-abc-123",
                "duration_ms": 1250,
                "spans": [
                    {"service": "order-service", "duration_ms": 45},
                    {"service": "payment-service", "duration_ms": 890},
                    {"service": "inventory-service", "duration_ms": 315},
                ],
            }
        ],
        "bottleneck_service": "payment-service",
    }


def check_dependencies(services: List[str]) -> List[DependencyCheck]:
    """Mock: Check health of dependencies (DB, downstream APIs, infrastructure)."""
    checks: List[DependencyCheck] = []
    dep_map = {
        "postgresql": {"status": "healthy", "latency_ms": 12.5, "error_rate": 0.0},
        "redis": {"status": "healthy", "latency_ms": 2.1, "error_rate": 0.0},
        "payment-service": {"status": "degraded", "latency_ms": 890, "error_rate": 4.2},
        "inventory-service": {"status": "healthy", "latency_ms": 45, "error_rate": 0.1},
        "kubernetes-api": {"status": "healthy", "latency_ms": 8, "error_rate": 0.0},
    }
    for dep in services:
        info = dep_map.get(dep, {"status": "unknown", "latency_ms": None, "error_rate": None})
        checks.append(DependencyCheck(
            component=dep,
            status=info["status"],
            latency_ms=info["latency_ms"],
            error_rate=info["error_rate"],
            details=(f"{dep} is {info['status']} "
                     f"(latency: {info['latency_ms']}ms, errors: {info['error_rate']}%)"),
        ))
    return checks


# --------------------------------------------------------------------------- #
# LLM-backed structured calls (with mock fallback)
# --------------------------------------------------------------------------- #
def _call_llm_structured(prompt: str, schema_model: type[BaseModel]) -> BaseModel:
    """Call Gemini with JSON-schema output; raise on failure so caller can mock."""
    client = _get_genai_client()
    if client:
        try:
            import google.genai.types as types  # type: ignore
            response = client.models.generate_content(
                model=LLM_MODEL,
                contents=prompt,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_schema=schema_model,
                ),
            )
            parsed = response.parsed
            if parsed is not None:
                return parsed
        except Exception:
            pass
    raise RuntimeError("LLM unavailable; using mock fallback")


# --------------------------------------------------------------------------- #
# Mock RCA (deterministic fallback)
# --------------------------------------------------------------------------- #
def _mock_rca(
    slo_deviation: SLODeviation,
    dependencies: List[DependencyCheck],
    metrics: dict,
    logs: dict,
    traces: dict,
) -> RCAResult:
    """Deterministic RCA when LLM is unavailable."""
    degraded_deps = [d for d in dependencies if d.status != "healthy"]
    evidence: List[EvidenceItem] = []
    contributing: List[str] = []
    ruled_out: List[str] = []

    evidence.append(EvidenceItem(
        source=TelemetrySource.PROMETHEUS,
        metric="http_request_duration_seconds p95",
        value=f"{metrics['metrics']['http_request_duration_seconds']['p95']}s",
        timestamp=_now(),
        correlation="p95 latency exceeds 200ms SLO threshold",
    ))
    evidence.append(EvidenceItem(
        source=TelemetrySource.LOKI,
        metric="error_log_count",
        value=f"{logs['error_logs']} errors in {logs['time_window_minutes']}min",
        timestamp=_now(),
        correlation="Spike in connection refused and deadline exceeded errors",
    ))
    evidence.append(EvidenceItem(
        source=TelemetrySource.TEMPO,
        metric="slowest_trace_duration_ms",
        value=f"{traces['slow_traces'][0]['duration_ms'] if traces['slow_traces'] else 0}ms",
        timestamp=_now(),
        correlation=f"Bottleneck identified in {traces['bottleneck_service']}",
    ))

    if degraded_deps:
        for d in degraded_deps:
            contributing.append(
                f"{d.component} is {d.status} (latency: {d.latency_ms}ms, errors: {d.error_rate}%)"
            )
    else:
        ruled_out.append("Dependency failure - all downstream services healthy")

    if degraded_deps:
        bottleneck = degraded_deps[0]
        root_cause = (
            f"Degraded dependency: {bottleneck.component} showing {bottleneck.status} status "
            f"with {bottleneck.latency_ms}ms latency and {bottleneck.error_rate}% error rate. "
            f"Correlated with trace bottleneck in {traces['bottleneck_service']}."
        )
        confidence = "High"
        confidence_score = 0.85
    else:
        root_cause = (
            "Resource exhaustion on order-service pods (CPU 78.5%, memory 82.1%). "
            "No downstream dependency failures detected."
        )
        confidence = "Medium"
        confidence_score = 0.65

    return RCAResult(
        probable_root_cause=root_cause,
        confidence_level=confidence,
        confidence_score=confidence_score,
        evidence=evidence,
        contributing_factors=contributing,
        ruled_out=ruled_out,
        historical_incidents=["INC-2026-1015", "INC-2026-0922"],
        runbooks_referenced=["docs/runbooks/pod-crashloop.md", "docs/runbooks/high-latency.md"],
    )


# --------------------------------------------------------------------------- #
# Mock Remediation Planner
# --------------------------------------------------------------------------- #
def _mock_remediation_planner(
    rca: RCAResult,
    dependencies: List[DependencyCheck],
) -> List[RemediationAction]:
    """Deterministically propose remediation actions based on RCA."""
    actions: List[RemediationAction] = []
    degraded_deps = [d for d in dependencies if d.status != "healthy"]

    if degraded_deps:
        actions.append(RemediationAction(
            action_type=ActionType.RESTART_REPLICA,
            target="payment-service",
            description="Restart unhealthy payment-service replicas to clear connection issues",
            risk_level=ActionRiskLevel.SAFE,
            requires_approval=False,
            estimated_impact="Clears stuck connections, restores payment processing",
            rollback_plan="Rollback to previous deployment if new pods fail health checks",
            parameters={"replicas_to_restart": "all"},
        ))
        actions.append(RemediationAction(
            action_type=ActionType.SCALE_DEPLOYMENT,
            target="payment-service",
            description="Scale payment-service from 2 to 4 replicas to handle backlog",
            risk_level=ActionRiskLevel.SAFE,
            requires_approval=False,
            estimated_impact="Increases throughput, reduces queue depth",
            rollback_plan="Scale back to 2 replicas if error rate persists",
            parameters={"desired_replicas": 4},
        ))
    else:
        actions.append(RemediationAction(
            action_type=ActionType.SCALE_DEPLOYMENT,
            target="order-service",
            description="Scale order-service from 2 to 4 replicas to relieve CPU/memory pressure",
            risk_level=ActionRiskLevel.SAFE,
            requires_approval=False,
            estimated_impact="Distributes load, reduces per-pod resource utilization",
            rollback_plan="Scale back to 2 replicas once latency normalizes",
            parameters={"desired_replicas": 4},
        ))

    actions.append(RemediationAction(
        action_type=ActionType.INITIATE_ROLLBACK,
        target="order-service",
        description="Rollback order-service to previous stable version",
        risk_level=ActionRiskLevel.RISKY,
        requires_approval=True,
        estimated_impact="Reverts recent deployment changes that may have caused regression",
        rollback_plan="Re-roll forward if rollback does not resolve issue",
        parameters={"target_version": "previous"},
    ))

    return actions


# --------------------------------------------------------------------------- #
# Mock Verification
# --------------------------------------------------------------------------- #
def _mock_verify_slo(service: str, slo_threshold: float) -> dict:
    """Mock: Verify service health against SLO after remediation."""
    import random
    current_p95 = random.uniform(0.08, 0.18)  # Below SLO threshold
    slo_met = current_p95 <= slo_threshold
    return {
        "service": service,
        "slo_threshold_seconds": slo_threshold,
        "observed_p95_seconds": round(current_p95, 3),
        "slo_met": slo_met,
        "verified_at": _now(),
        "checks": {
            "latency": "pass" if slo_met else "fail",
            "error_rate": "pass",
            "pod_health": "pass",
        },
    }


# --------------------------------------------------------------------------- #
# Main Incident Investigation Agent
# --------------------------------------------------------------------------- #
class IncidentInvestigationAgent:
    """
    AI-Assisted Incident Investigation Agent.

    Safety guarantees:
      - SAFE actions auto-execute without approval
      - RISKY actions require explicit human approval via /approve endpoint
      - AI cannot execute RISKY actions autonomously
      - All actions are logged with full audit trail
    """

    def __init__(self) -> None:
        self.store = incident_store

    # ------------------------------------------------------------------ #
    # Step 1: Detect
    # ------------------------------------------------------------------ #
    def detect_incident(
        self,
        title: str,
        severity: IncidentSeverity,
        slo_deviation: SLODeviation,
        affected_services: List[str],
    ) -> str:
        """Create a new incident from SLO deviation detection."""
        incident_id = "INC-" + hashlib.sha256(
            (title + slo_deviation.detection_timestamp).encode()
        ).hexdigest()[:8].upper()

        record = self.store.create_incident(
            incident_id=incident_id,
            title=title,
            severity=severity,
            slo_deviation=slo_deviation.model_dump(),
        )
        self.store.add_timeline_event(
            incident_id,
            "incident_detected",
            f"SLO deviation detected: {slo_deviation.metric_name} at {slo_deviation.current_value} "
            f"(threshold: {slo_deviation.slo_threshold})",
            actor="observability-platform",
        )
        return incident_id

    # ------------------------------------------------------------------ #
    # Step 2-3: Investigate & Correlate
    # ------------------------------------------------------------------ #
    def investigate(
        self,
        incident_id: str,
        affected_services: List[str],
    ) -> InvestigationResult:
        """Run the full investigation: collect telemetry, correlate, produce RCA."""
        record = self.store.get_incident(incident_id)
        if not record:
            raise ValueError(f"Incident {incident_id} not found")

        self.store.update_status(incident_id, IncidentStatus.INVESTIGATING)
        self.store.add_timeline_event(
            incident_id, "investigation_started",
            "AI agent collecting metrics, logs, and traces",
            actor="ai-incident-agent",
        )

        all_metrics: Dict[str, dict] = {}
        all_logs: Dict[str, dict] = {}
        all_traces: Dict[str, dict] = {}
        all_deps: List[DependencyCheck] = []

        total_input_tokens = 0
        total_output_tokens = 0

        for svc in affected_services:
            m = collect_metrics(svc)
            l = collect_logs(svc)
            t = collect_traces(svc)
            all_metrics[svc] = m
            all_logs[svc] = l
            all_traces[svc] = t
            all_deps.extend(check_dependencies([svc, "postgresql", "redis", "payment-service", "inventory-service"]))

            total_input_tokens += estimate_tokens(str(m) + str(l) + str(t))
            total_output_tokens += estimate_tokens(str(m) + str(l) + str(t))

        seen = set()
        unique_deps: List[DependencyCheck] = []
        for d in all_deps:
            if d.component not in seen:
                seen.add(d.component)
                unique_deps.append(d)

        self.store.add_timeline_event(
            incident_id, "telemetry_collected",
            f"Collected metrics, logs, traces for {len(affected_services)} services",
            actor="ai-incident-agent",
        )

        slo_dev = SLODeviation(**record.slo_deviation)
        primary_service = affected_services[0] if affected_services else "order-service"

        try:
            rca = _call_llm_structured(
                self._build_rca_prompt(slo_dev, unique_deps, all_metrics, all_logs, all_traces),
                RCAResult,
            )
            used_mock = False
        except Exception:
            rca = _mock_rca(slo_dev, unique_deps, all_metrics[primary_service],
                           all_logs[primary_service], all_traces[primary_service])
            used_mock = True

        total_output_tokens += estimate_tokens(rca.model_dump_json())

        self.store.add_timeline_event(
            incident_id, "rca_completed",
            f"Root cause: {rca.probable_root_cause[:100]}... (confidence: {rca.confidence_level})",
            actor="ai-incident-agent",
        )

        proposed_actions = _mock_remediation_planner(rca, unique_deps)
        auto_actions = [a for a in proposed_actions if not a.requires_approval]
        pending_actions = [a for a in proposed_actions if a.requires_approval]

        for action in pending_actions:
            approval = ApprovalRequest(
                incident_id=incident_id,
                action=action,
                requested_at=_now(),
                expires_at=(datetime.now(timezone.utc) + timedelta(hours=4)).isoformat(),
            )
            self.store.create_approval_request(approval)
            self.store.add_timeline_event(
                incident_id, "approval_requested",
                f"Human approval required: {action.action_type.value} on {action.target}",
                actor="ai-incident-agent",
            )

        total_output_tokens += estimate_tokens(
            str(proposed_actions) + str(auto_actions) + str(pending_actions)
        )

        total_cost = estimate_cost(total_input_tokens, total_output_tokens)

        result = InvestigationResult(
            incident_id=incident_id,
            status=IncidentStatus.RCA_PENDING,
            slo_deviation=slo_dev,
            dependency_checks=unique_deps,
            rca=rca,
            proposed_actions=proposed_actions,
            auto_executable_actions=auto_actions,
            pending_approval_actions=pending_actions,
            investigation_summary=(
                f"Investigation complete for {incident_id}. "
                f"Root cause: {rca.probable_root_cause}. "
                f"Confidence: {rca.confidence_level} ({rca.confidence_score}). "
                f"{len(auto_actions)} auto-executable actions, "
                f"{len(pending_actions)} actions pending human approval."
            ),
            tokens_used=total_input_tokens + total_output_tokens,
            estimated_cost_usd=total_cost,
        )

        self.store.save_investigation(incident_id, result)
        self.store.add_timeline_event(
            incident_id, "investigation_summary",
            result.investigation_summary,
            actor="ai-incident-agent",
        )

        return result

    # ------------------------------------------------------------------ #
    # Step 5b: Execute SAFE actions automatically
    # ------------------------------------------------------------------ #
    def execute_safe_actions(
        self,
        incident_id: str,
    ) -> List[dict]:
        """Execute all SAFE (auto-approved) remediation actions."""
        record = self.store.get_incident(incident_id)
        if not record or not record.investigation:
            raise ValueError(f"No investigation found for {incident_id}")

        inv = record.investigation
        results: List[dict] = []

        self.store.update_status(incident_id, IncidentStatus.REMEDIATING)

        for action in inv.auto_executable_actions:
            self.store.add_timeline_event(
                incident_id, "action_executing",
                f"Auto-executing: {action.action_type.value} on {action.target}",
                actor="ai-incident-agent",
            )
            exec_result = {
                "action": action.action_type.value,
                "target": action.target,
                "status": "executed",
                "executed_at": _now(),
                "details": f"Successfully executed {action.action_type.value} on {action.target}",
            }
            self.store.record_executed_action(incident_id, action, exec_result)
            results.append(exec_result)

            self.store.add_timeline_event(
                incident_id, "action_completed",
                f"Completed: {action.action_type.value} on {action.target}",
                actor="ai-incident-agent",
            )

        return results

    # ------------------------------------------------------------------ #
    # Step 6: Verify
    # ------------------------------------------------------------------ #
    def verify_remediation(
        self,
        incident_id: str,
        service: str,
        slo_threshold: float = 0.20,
    ) -> dict:
        """Verify service health against SLO after remediation."""
        record = self.store.get_incident(incident_id)
        if not record:
            raise ValueError(f"Incident {incident_id} not found")

        self.store.update_status(incident_id, IncidentStatus.VERIFYING)
        self.store.add_timeline_event(
            incident_id, "verification_started",
            f"Verifying {service} against SLO threshold {slo_threshold}s",
            actor="ai-incident-agent",
        )

        verification = _mock_verify_slo(service, slo_threshold)
        self.store.save_verification(incident_id, verification)

        self.store.add_timeline_event(
            incident_id, "verification_completed",
            f"SLO met: {verification['slo_met']}, observed p95: {verification['observed_p95_seconds']}s",
            actor="ai-incident-agent",
        )

        return verification

    # ------------------------------------------------------------------ #
    # Helper: Build RCA prompt for LLM
    # ------------------------------------------------------------------ #
    def _build_rca_prompt(
        self,
        slo_dev: SLODeviation,
        deps: List[DependencyCheck],
        metrics: dict,
        logs: dict,
        traces: dict,
    ) -> str:
        return (
            "You are an SRE incident investigation agent. Analyze the following telemetry "
            "and produce a root cause analysis in strict JSON.\n\n"
            f"SLO DEVIATION: {slo_dev.model_dump_json()}\n\n"
            f"DEPENDENCY CHECKS: {[d.model_dump() for d in deps]}\n\n"
            f"METRICS: {metrics}\n\n"
            f"LOGS: {logs}\n\n"
            f"TRACES: {traces}\n\n"
            "Return ONLY valid JSON matching this schema:\n"
            "{probable_root_cause: string, confidence_level: 'High'|'Medium'|'Low', "
            "confidence_score: 0.0-1.0, evidence: [{source, metric, value, timestamp, correlation}], "
            "contributing_factors: string[], ruled_out: string[], "
            "historical_incidents: string[], runbooks_referenced: string[]}\n\nJSON:"
        )


# --------------------------------------------------------------------------- #
# Singleton instance
# --------------------------------------------------------------------------- #
incident_agent = IncidentInvestigationAgent()
