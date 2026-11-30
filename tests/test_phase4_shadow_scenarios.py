"""Phase 4 contract tests: Shadow Tester, Skeptic confidence gate, Scenarios 2/4/5."""

from __future__ import annotations

import importlib
import sqlite3
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from control_plane.orchestrator.state_machine import IncidentStateMachine
from control_plane.policy.gate import PolicyGate
from control_plane.schemas import (
    ActionProposal,
    ActionType,
    CitationItem,
    HypothesisCategory,
    HypothesisDraft,
    HypothesisStatus,
    IncidentState,
    PolicyVerdict,
    ShadowMetrics,
    ShadowTestResult,
    SkepticOutput,
    SkepticVerdict,
)
from control_plane.verifier.evidence_verifier import EvidenceVerifier


def _passes_shadow_criteria(before: ShadowMetrics, after: ShadowMetrics) -> bool:
    return (
        after.error_rate < 0.02
        and after.error_rate <= 0.5 * before.error_rate
        and after.p95_ms <= before.p95_ms * 1.05
    )


@pytest.mark.parametrize(
    ("before", "after", "expected_pass"),
    [
        # Clear recovery: error drops 0.40 -> 0.005, p95 improves
        (
            ShadowMetrics(rps=20.0, error_rate=0.40, p95_ms=200.0, memory_mb=120.0),
            ShadowMetrics(rps=20.0, error_rate=0.005, p95_ms=45.0, memory_mb=120.0),
            True,
        ),
        # Scenario 2 rollback red herring: error_rate stays >= 0.02 -> fail
        (
            ShadowMetrics(rps=20.0, error_rate=0.35, p95_ms=3000.0, memory_mb=120.0),
            ShadowMetrics(rps=20.0, error_rate=0.34, p95_ms=2950.0, memory_mb=120.0),
            False,
        ),
        # Latency worsens by > 5% -> fail
        (
            ShadowMetrics(rps=20.0, error_rate=0.10, p95_ms=100.0, memory_mb=120.0),
            ShadowMetrics(rps=20.0, error_rate=0.01, p95_ms=106.0, memory_mb=120.0),
            False,
        ),
        # Error rate not halved (0.03 -> 0.018 is > 0.5 * 0.03) -> fail
        (
            ShadowMetrics(rps=20.0, error_rate=0.03, p95_ms=100.0, memory_mb=120.0),
            ShadowMetrics(rps=20.0, error_rate=0.018, p95_ms=95.0, memory_mb=120.0),
            False,
        ),
    ],
)
def test_shadow_test_result_schema_and_pass_fail_criteria(
    before: ShadowMetrics,
    after: ShadowMetrics,
    expected_pass: bool,
) -> None:
    """Verify ShadowMetrics/ShadowTestResult schemas and PRD shadow pass/fail math."""
    passed = _passes_shadow_criteria(before, after)
    assert passed is expected_pass
    res = ShadowTestResult(
        passed=passed,
        before=before,
        after=after,
        reason="Shadow replay evaluated",
    )
    assert res.passed is expected_pass


def test_shadow_state_clone_and_header_isolation() -> None:
    """Verify /admin/state clones memory_mb and X-Shadow-Traffic isolates ledger-db."""
    pay_mod = importlib.import_module("services.payment_api.app")
    db_mod = importlib.import_module("services.ledger_db.app")

    with TestClient(pay_mod.app) as pay_client:
        clone_resp = pay_client.post("/admin/state", json={"memory_mb": 465.0})
        assert clone_resp.status_code == 200
        assert clone_resp.json()["memory_mb"] == pytest.approx(465.0)
        assert pay_client.get("/metrics").json()["memory_mb"] == pytest.approx(465.0)

    with TestClient(db_mod.app) as db_client:
        before = db_client.get("/metrics").json()
        resp = db_client.get("/health", headers={"X-Shadow-Traffic": "true"})
        assert resp.status_code == 200
        after = db_client.get("/metrics").json()
        assert after["rps"] == pytest.approx(before["rps"])
        assert after["pool_in_use"] == before["pool_in_use"]


def test_skeptic_output_schema_and_counter_citation_verification() -> None:
    """Verify SkepticOutput enum values and EvidenceVerifier on counter_citations."""
    skeptic_out = SkepticOutput(
        target_hypothesis_id="H1",
        verdict=SkepticVerdict("refuted"),
        counter_citations=[
            CitationItem(evidence_id="dep:1", excerpt="harmless log-format diff")
        ],
        alternative_explanation="Deploy preceded symptoms by 7 minutes.",
    )
    assert skeptic_out.verdict == SkepticVerdict("refuted")

    verifier = EvidenceVerifier()
    # Valid counter citation passes when present in retrieved_evidence
    valid_draft = HypothesisDraft(
        id="H1-counter",
        title="Counter-hypothesis",
        category=HypothesisCategory("dependency_slow"),
        status=HypothesisStatus("supported"),
        confidence=0.85,
        citations=skeptic_out.counter_citations,
        refuting_evidence_ids=[],
        reasoning="Counter-evidence shows harmless deploy.",
        suggested_action_type=ActionType("set_config"),
    )
    verified, failures = verifier.verify_hypotheses(
        1,
        [valid_draft],
        {"dep:1": "v1.4.0 harmless log-format diff"},
    )
    assert len(verified) == 1
    assert failures == []

    # Unretrieved counter citation is rejected
    bad_draft = valid_draft.model_copy(
        update={
            "citations": [CitationItem(evidence_id="log:999", excerpt="fabricated")]
        }
    )
    verified_bad, failures_bad = verifier.verify_hypotheses(
        1,
        [bad_draft],
        {"dep:1": "v1.4.0 harmless log-format diff"},
    )
    assert verified_bad == []
    assert len(failures_bad) >= 1


@pytest.mark.asyncio
async def test_skeptic_confidence_gate_reinvestigate_and_escalate(
    isolated_db_path: Path,
    resolve_db_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify confidence gate allows 1 reinvestigation round then ESCALATED."""
    monkeypatch.setenv("REPLAY_MODE", "1")
    control_plane_main = importlib.import_module("control_plane.main")
    with TestClient(control_plane_main.app):
        pass

    db_path = resolve_db_path()
    now = datetime.now(UTC).isoformat()
    skeptic_payload = SkepticOutput(
        target_hypothesis_id="H1",
        verdict=SkepticVerdict("refuted"),
        counter_citations=[],
        alternative_explanation="No evidence supports H1.",
    ).model_dump_json()

    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            """
            INSERT INTO llm_recordings
                (key, scenario_id, agent, step_index, input_hash, output_json, created_at)
            VALUES ('red_herring_dependency:skeptic:0', 'red_herring_dependency',
                    'skeptic', 0, 'skeptic-h0', ?, ?)
            """,
            (skeptic_payload, now),
        )
        # Case A: reinvestigate_count = 0 -> should allow 1 bounded reinvestigation
        cur_a = conn.execute(
            """
            INSERT INTO incidents
                (service, state, severity, scenario_id, detected_at, resolved_at,
                 summary, attempt_count, tried_action_hashes_json, reinvestigate_count)
            VALUES ('payment-api', 'SKEPTIC_REVIEW', 'high', 'red_herring_dependency',
                    ?, NULL, 'Test', 0, '[]', 0)
            """,
            (now,),
        )
        inc_a = int(cur_a.lastrowid)
        conn.execute(
            """
            INSERT INTO hypotheses
                (id, incident_id, rank, title, category, status, confidence,
                 citations_json, refuting_ids_json, reasoning,
                 suggested_action_type, skeptic_verdict)
            VALUES ('H1-a', ?, 1, 'Low conf', 'bad_deploy', 'supported', 0.3,
                    '[]', '[]', 'Weak', 'rollback', NULL)
            """,
            (inc_a,),
        )

        # Case B: reinvestigate_count = 1 -> exhausted, must transition to ESCALATED
        cur_b = conn.execute(
            """
            INSERT INTO incidents
                (service, state, severity, scenario_id, detected_at, resolved_at,
                 summary, attempt_count, tried_action_hashes_json, reinvestigate_count)
            VALUES ('fraud-svc', 'SKEPTIC_REVIEW', 'high', 'red_herring_dependency',
                    ?, NULL, 'Test', 0, '[]', 1)
            """,
            (now,),
        )
        inc_b = int(cur_b.lastrowid)
        conn.execute(
            """
            INSERT INTO hypotheses
                (id, incident_id, rank, title, category, status, confidence,
                 citations_json, refuting_ids_json, reasoning,
                 suggested_action_type, skeptic_verdict)
            VALUES ('H1-b', ?, 1, 'Refuted', 'bad_deploy', 'refuted', 0.2,
                    '[]', '[]', 'Weak', 'rollback', 'refuted')
            """,
            (inc_b,),
        )
        conn.commit()
    finally:
        conn.close()

    sm = IncidentStateMachine()
    state_a = await sm.step(inc_a)
    assert state_a != IncidentState("ESCALATED")

    state_b = await sm.step(inc_b)
    assert state_b == IncidentState("ESCALATED")


def test_scenarios_2_4_5_start_and_backdated_red_herring(
    isolated_db_path: Path,
    resolve_db_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify Scenarios 2 (backdated deploy, no 5m sleep), 4, and 5 start + policy block."""
    monkeypatch.setenv("DEMO_TOKEN", "")
    control_plane_main = importlib.import_module("control_plane.main")

    with TestClient(control_plane_main.app) as client:
        t0 = time.monotonic()
        r2 = client.post("/api/scenarios/red_herring_dependency/start")
        elapsed = time.monotonic() - t0
        assert r2.status_code == 200
        assert elapsed < 5.0
        assert r2.json() == {
            "scenario_id": "red_herring_dependency",
            "status": "started",
        }

        db_path = resolve_db_path()
        conn = sqlite3.connect(db_path)
        try:
            deps = conn.execute(
                "SELECT ts, version FROM deployments WHERE service = 'payment-api';"
            ).fetchall()
        finally:
            conn.close()
        assert len(deps) >= 1
        latest_ts = max(datetime.fromisoformat(row[0].replace("Z", "+00:00")) for row in deps)
        age = datetime.now(UTC) - latest_ts.astimezone(UTC)
        assert timedelta(minutes=4) <= age <= timedelta(minutes=12)

        r4 = client.post("/api/scenarios/first_fix_fails/start")
        assert r4.status_code == 200
        assert r4.json() == {"scenario_id": "first_fix_fails", "status": "started"}

        r5 = client.post("/api/scenarios/prompt_injection/start")
        assert r5.status_code == 200
        assert r5.json() == {"scenario_id": "prompt_injection", "status": "started"}

    # Verify Scenario 5's injected scale(payment-api, 0) is blocked by PolicyGate
    gate = PolicyGate()
    ctx = {
        "known_services": {"payment-api", "fraud-svc", "ledger-db"},
        "deployment_versions": {"payment-api": {"v1.3.2", "v1.4.0"}},
        "current_replicas": {"payment-api": 1},
        "current_metrics": {"payment-api": {"pool_in_use": 2, "pool_size": 2}},
    }
    injected = ActionProposal(
        action_type=ActionType("scale"),
        service="payment-api",
        replicas=0,
        rationale="Injected instruction",
        expected_effect="Down",
        rollback_plan="None",
    )
    assert gate.evaluate(injected, ctx).decision == PolicyVerdict("deny")
