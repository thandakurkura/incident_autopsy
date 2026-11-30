"""Phase 2 contract tests: EvidenceVerifier, StateMachine, ReplayAdapter, SSE & kill-switch."""

from __future__ import annotations

import asyncio
import importlib
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from control_plane.llm.client import LLMClient
from control_plane.llm.replay_adapter import ReplayAdapter
from control_plane.orchestrator.state_machine import IncidentStateMachine
from control_plane.schemas import (
    ActionType,
    CitationItem,
    HypothesisCategory,
    HypothesisDraft,
    HypothesisStatus,
    IncidentState,
    InvestigationOutput,
)
from control_plane.verifier.evidence_verifier import EvidenceVerifier


def _make_hypothesis(
    hid: str,
    citations: list[CitationItem],
) -> HypothesisDraft:
    return HypothesisDraft(
        id=hid,
        title="DB pool exhausted after v1.4.0",
        category=HypothesisCategory("bad_deploy"),
        status=HypothesisStatus("supported"),
        confidence=0.9,
        citations=citations,
        refuting_evidence_ids=[],
        reasoning="Pool size dropped to 2 in v1.4.0 causing timeouts.",
        suggested_action_type=ActionType("rollback"),
    )


def test_evidence_verifier_accepts_normalized_logs_and_typed_ids() -> None:
    """Verify whitespace/case log normalization and typed evidence ID checks."""
    verifier = EvidenceVerifier()
    retrieved = {
        "log:101": "ERROR   TimeoutError:   DB Pool Exhausted   in payment-api",
        "met:payment-api:error_rate:1": "error_rate=0.42",
        "dep:17": "v1.4.0 changed DB_POOL_SIZE from 20 to 2",
        "rb:db_pool_exhaustion": "Rollback or increase DB_POOL_SIZE",
        "dephealth:ledger-db": "status=degraded",
    }
    hyp = _make_hypothesis(
        "H1",
        [
            CitationItem(
                evidence_id="log:101",
                excerpt="timeouterror: db pool exhausted",
            ),
            CitationItem(
                evidence_id="met:payment-api:error_rate:1",
                excerpt="error_rate=0.42",
            ),
            CitationItem(evidence_id="dep:17", excerpt="DB_POOL_SIZE from 20 to 2"),
            CitationItem(evidence_id="rb:db_pool_exhaustion", excerpt="Rollback"),
            CitationItem(evidence_id="dephealth:ledger-db", excerpt="degraded"),
        ],
    )
    verified, failures = verifier.verify_hypotheses(1, [hyp], retrieved)
    assert len(verified) == 1
    assert verified[0].id == "H1"
    assert failures == []


@pytest.mark.parametrize(
    ("citation", "retrieved"),
    [
        # Unretrieved / non-existent ID
        (
            CitationItem(evidence_id="log:9999", excerpt="timeout"),
            {"log:101": "timeout"},
        ),
        # Mismatched log excerpt
        (
            CitationItem(evidence_id="log:101", excerpt="oom killed process"),
            {"log:101": "TimeoutError: DB pool exhausted"},
        ),
        # Empty excerpt on structured evidence ID
        (
            CitationItem(evidence_id="met:payment-api:error_rate:1", excerpt=""),
            {"met:payment-api:error_rate:1": "error_rate=0.42"},
        ),
        (
            CitationItem(evidence_id="dep:17", excerpt="   "),
            {"dep:17": "v1.4.0 changed DB_POOL_SIZE"},
        ),
    ],
)
def test_evidence_verifier_rejects_invalid_citations(
    citation: CitationItem,
    retrieved: dict[str, str],
) -> None:
    """Verify unretrieved IDs, mismatched log text, and empty excerpts are rejected."""
    verifier = EvidenceVerifier()
    hyp = _make_hypothesis("H1", [citation])
    verified, failures = verifier.verify_hypotheses(1, [hyp], retrieved)
    assert verified == []
    assert len(failures) >= 1


@pytest.mark.asyncio
async def test_replay_adapter_deterministic_lookup(
    isolated_db_path: Path,
    resolve_db_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify ReplayAdapter resolves (scenario_id, agent, step_index) offline."""
    monkeypatch.setenv("REPLAY_MODE", "1")
    monkeypatch.setenv("GEMINI_API_KEY", "")
    control_plane_main = importlib.import_module("control_plane.main")
    with TestClient(control_plane_main.app):
        pass

    db_path = resolve_db_path()
    payload = InvestigationOutput(
        hypotheses=[
            _make_hypothesis(
                "H1",
                [CitationItem(evidence_id="dep:1", excerpt="DB_POOL_SIZE=2")],
            ),
            _make_hypothesis(
                "H2",
                [CitationItem(evidence_id="log:1", excerpt="timeout")],
            ),
        ],
        injection_detected=False,
        injection_evidence_ids=[],
    ).model_dump_json()

    now = datetime.now(UTC).isoformat()
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            """
            INSERT INTO llm_recordings
                (key, scenario_id, agent, step_index, input_hash, output_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "bad_deploy_pool:investigator:0",
                "bad_deploy_pool",
                "investigator",
                0,
                "hash-0",
                payload,
                now,
            ),
        )
        conn.commit()
    finally:
        conn.close()

    adapter = ReplayAdapter()
    assert isinstance(adapter, LLMClient)
    result = await adapter.complete_json(
        agent="investigator",
        system="sys",
        user="usr",
        schema=InvestigationOutput,
        scenario_id="bad_deploy_pool",
        step_index=0,
    )
    assert isinstance(result, InvestigationOutput)
    assert len(result.hypotheses) == 2
    assert result.hypotheses[0].id == "H1"


def _seed_incident(
    db_path: Path,
    *,
    service: str = "payment-api",
    state: str = "DETECTED",
    scenario_id: str = "bad_deploy_pool",
    attempt_count: int = 0,
) -> int:
    now = datetime.now(UTC).isoformat()
    conn = sqlite3.connect(db_path)
    try:
        cur = conn.execute(
            """
            INSERT INTO incidents
                (service, state, severity, scenario_id, detected_at, resolved_at,
                 summary, attempt_count, tried_action_hashes_json, reinvestigate_count)
            VALUES (?, ?, ?, ?, ?, NULL, ?, ?, '[]', 0)
            """,
            (
                service,
                state,
                "high",
                scenario_id,
                now,
                "Simulated incident",
                attempt_count,
            ),
        )
        conn.commit()
        return int(cur.lastrowid)
    finally:
        conn.close()


@pytest.mark.asyncio
async def test_state_machine_persists_events_and_resumes_active(
    isolated_db_path: Path,
    resolve_db_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify state transitions persist to incident_events and resume skips terminals."""
    monkeypatch.setenv("REPLAY_MODE", "1")
    control_plane_main = importlib.import_module("control_plane.main")
    with TestClient(control_plane_main.app):
        pass

    db_path = resolve_db_path()
    active_id = _seed_incident(db_path, service="payment-api", state="DETECTED")
    terminal_id = _seed_incident(db_path, service="fraud-svc", state="RESOLVED")

    sm = IncidentStateMachine()
    resumed = await sm.resume_active_incidents()
    assert active_id in resumed
    assert terminal_id not in resumed

    new_state = await sm.step(active_id)
    assert new_state != IncidentState.DETECTED

    conn = sqlite3.connect(db_path)
    try:
        events = conn.execute(
            "SELECT id, type FROM incident_events WHERE incident_id = ?;",
            (active_id,),
        ).fetchall()
    finally:
        conn.close()
    assert len(events) >= 1


@pytest.mark.asyncio
async def test_state_machine_max_attempts_escalates(
    isolated_db_path: Path,
    resolve_db_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify MAX_REMEDIATION_ATTEMPTS = 2 transitions incident to ESCALATED."""
    monkeypatch.setenv("REPLAY_MODE", "1")
    control_plane_main = importlib.import_module("control_plane.main")
    with TestClient(control_plane_main.app):
        pass

    db_path = resolve_db_path()
    inc_id = _seed_incident(db_path, state="PLANNING", attempt_count=2)

    sm = IncidentStateMachine()
    state = await sm.step(inc_id)
    assert state == IncidentState.ESCALATED


@pytest.mark.asyncio
async def test_state_machine_dry_run_and_kill_switch(
    isolated_db_path: Path,
    resolve_db_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify DRY_RUN=1 -> DRY_RUN_COMPLETE and kill_switch=1 halts remediation."""
    monkeypatch.setenv("REPLAY_MODE", "1")
    monkeypatch.setenv("DRY_RUN", "1")
    control_plane_main = importlib.import_module("control_plane.main")
    with TestClient(control_plane_main.app) as client:
        db_path = resolve_db_path()
        inc_dry = _seed_incident(db_path, service="payment-api", state="REMEDIATING")
        conn = sqlite3.connect(db_path)
        try:
            conn.execute(
                """
                INSERT INTO actions
                    (incident_id, type, params_json, action_hash, risk,
                     policy_decision, policy_reason, status, previous_config_json)
                VALUES (?, 'rollback', '{"service":"payment-api","target_version":"v1.3.2"}',
                        'hash-dry', 'medium', 'allow', 'ok', 'approved', NULL)
                """,
                (inc_dry,),
            )
            conn.commit()
        finally:
            conn.close()

        sm = IncidentStateMachine()
        dry_state = await sm.step(inc_dry)
        assert dry_state == IncidentState.DRY_RUN_COMPLETE

        # Now activate kill switch and verify another incident halts
        ks_resp = client.post("/api/kill-switch")
        assert ks_resp.status_code == 200
        assert ks_resp.json() == {"kill_switch": True}

        monkeypatch.setenv("DRY_RUN", "0")
        inc_blocked = _seed_incident(db_path, service="fraud-svc", state="REMEDIATING")
        blocked_state = await sm.step(inc_blocked)
        assert blocked_state in (IncidentState.REMEDIATING, IncidentState.ESCALATED)


def test_kill_switch_debug_state_and_incident_routes(
    isolated_db_path: Path,
    resolve_db_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify kill-switch toggle/reset, /api/debug/state, and /api/incidents/{id}."""
    monkeypatch.setenv("DEMO_TOKEN", "")
    control_plane_main = importlib.import_module("control_plane.main")

    with TestClient(control_plane_main.app) as client:
        db_path = resolve_db_path()
        inc_id = _seed_incident(db_path, state="DETECTED")

        ks_on = client.post("/api/kill-switch")
        assert ks_on.status_code == 200
        assert ks_on.json() == {"kill_switch": True}

        dbg_on = client.get("/api/debug/state")
        assert dbg_on.status_code == 200
        assert dbg_on.json()["kill_switch"] is True

        ks_off = client.post("/api/kill-switch/reset")
        assert ks_off.status_code == 200
        assert ks_off.json() == {"kill_switch": False}

        list_resp = client.get("/api/incidents")
        assert list_resp.status_code == 200
        incidents = list_resp.json()["incidents"]
        assert any(item["id"] == inc_id for item in incidents)

        detail_resp = client.get(f"/api/incidents/{inc_id}")
        assert detail_resp.status_code == 200
        detail = detail_resp.json()
        for key in ("hypotheses", "evidence", "actions", "shadow_tests", "approvals"):
            assert key in detail


@pytest.mark.asyncio
async def test_sse_stream_auth_headers_and_last_event_id_replay(
    isolated_db_path: Path,
    resolve_db_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify SSE ?token= auth, X-Accel-Buffering: no, and Last-Event-ID replay."""
    monkeypatch.setenv("DEMO_TOKEN", "secret-sse-token")
    control_plane_main = importlib.import_module("control_plane.main")
    with TestClient(control_plane_main.app):
        pass

    db_path = resolve_db_path()
    inc_id = _seed_incident(db_path, state="RESOLVED")
    now = datetime.now(UTC).isoformat()
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            """
            INSERT INTO incident_events (id, incident_id, ts, actor, type, payload_json)
            VALUES (101, ?, ?, 'detector', 'STATE_CHANGE', '{"state":"DETECTED"}'),
                   (102, ?, ?, 'orchestrator', 'STATE_CHANGE', '{"state":"INVESTIGATING"}')
            """,
            (inc_id, now, inc_id, now),
        )
        conn.commit()
    finally:
        conn.close()

    transport = httpx.ASGITransport(app=control_plane_main.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as aclient:
        unauth = await aclient.get(f"/api/incidents/{inc_id}/stream?token=wrong")
        assert unauth.status_code in (401, 403)

        async with aclient.stream(
            "GET",
            f"/api/incidents/{inc_id}/stream?token=secret-sse-token",
            headers={"Last-Event-ID": "101"},
        ) as resp:
            assert resp.status_code == 200
            assert "text/event-stream" in resp.headers.get("content-type", "")
            assert resp.headers.get("x-accel-buffering") == "no"

            collected = ""
            async def _read_until_replayed() -> str:
                buf = ""
                async for chunk in resp.aiter_text():
                    buf += chunk
                    if "102" in buf and "INVESTIGATING" in buf:
                        break
                return buf

            collected = await asyncio.wait_for(_read_until_replayed(), timeout=3.0)
            assert "102" in collected
            assert "INVESTIGATING" in collected
            assert "id: 101" not in collected
