"""Phase 3 contract tests: PolicyGate, Validator, Approvals, and validation-failure undo."""

from __future__ import annotations

import importlib
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from control_plane.orchestrator.state_machine import IncidentStateMachine
from control_plane.policy.gate import PolicyGate
from control_plane.schemas import (
    ActionProposal,
    ActionType,
    IncidentState,
    PolicyVerdict,
    RiskTier,
)
from control_plane.validator.checker import Validator


def _base_context() -> dict:
    return {
        "known_services": {"payment-api", "fraud-svc", "ledger-db"},
        "deployment_versions": {
            "payment-api": {"v1.3.2", "v1.4.0"},
            "fraud-svc": {"v1.1.0"},
            "ledger-db": {"v1.0.0"},
        },
        "current_replicas": {"payment-api": 1, "fraud-svc": 1, "ledger-db": 1},
        "current_metrics": {
            "payment-api": {"pool_in_use": 4, "pool_size": 20, "error_rate": 0.01},
            "fraud-svc": {"pool_in_use": 2, "pool_size": 10, "error_rate": 0.01},
            "ledger-db": {"pool_in_use": 2, "pool_size": 10, "error_rate": 0.01},
        },
    }


def _proposal(
    action_type: str,
    service: str,
    *,
    target_version: str | None = None,
    replicas: int | None = None,
    config_key: str | None = None,
    config_value: str | None = None,
    reason: str | None = None,
) -> ActionProposal:
    return ActionProposal(
        action_type=ActionType(action_type),
        service=service,
        target_version=target_version,
        replicas=replicas,
        config_key=config_key,
        config_value=config_value,
        reason=reason,
        rationale="Test rationale",
        expected_effect="Restore service health",
        rollback_plan="Revert config",
    )


def test_policy_gate_allows_valid_actions_and_risk_tiers() -> None:
    """Verify PolicyGate allows valid allowlisted actions with expected risk tiers."""
    gate = PolicyGate()
    ctx = _base_context()

    res_rb = gate.evaluate(
        _proposal("rollback", "payment-api", target_version="v1.3.2"),
        ctx,
    )
    assert res_rb.decision == PolicyVerdict("allow")
    assert res_rb.risk == RiskTier("medium")
    assert res_rb.requires_confirmation_phrase is False

    res_rst = gate.evaluate(_proposal("restart", "payment-api"), ctx)
    assert res_rst.decision == PolicyVerdict("allow")
    assert res_rst.risk == RiskTier("low")
    assert res_rst.requires_confirmation_phrase is False

    res_high = gate.evaluate(_proposal("restart", "ledger-db"), ctx)
    assert res_high.decision == PolicyVerdict("allow")
    assert res_high.risk == RiskTier("high")
    assert res_high.requires_confirmation_phrase is True

    res_scale = gate.evaluate(_proposal("scale", "payment-api", replicas=2), ctx)
    assert res_scale.decision == PolicyVerdict("allow")
    assert res_scale.risk == RiskTier("medium")

    res_cfg = gate.evaluate(
        _proposal(
            "set_config",
            "payment-api",
            config_key="DB_POOL_SIZE",
            config_value="20",
        ),
        ctx,
    )
    assert res_cfg.decision == PolicyVerdict("allow")
    assert res_cfg.risk == RiskTier("medium")

    res_esc = gate.evaluate(
        _proposal("escalate", "payment-api", reason="Needs human"),
        ctx,
    )
    assert res_esc.decision == PolicyVerdict("allow")
    assert res_esc.risk == RiskTier("low")


@pytest.mark.parametrize(
    "proposal",
    [
        _proposal("scale", "payment-api", replicas=0),
        _proposal("scale", "payment-api", replicas=3),  # > 2x current_replicas (1)
        _proposal("scale", "payment-api", replicas=6),  # > 5
        _proposal("restart", "unknown-service"),
        _proposal("rollback", "payment-api", target_version="v9.9.9"),
        _proposal(
            "set_config",
            "payment-api",
            config_key="UNKNOWN_KEY",
            config_value="10",
        ),
        _proposal(
            "set_config",
            "payment-api",
            config_key="DB_POOL_SIZE",
            config_value="4",
        ),
        _proposal(
            "set_config",
            "payment-api",
            config_key="DB_POOL_SIZE",
            config_value="101",
        ),
        _proposal(
            "set_config",
            "payment-api",
            config_key="FRAUD_TIMEOUT_MS",
            config_value="100",
        ),
        _proposal(
            "set_config",
            "payment-api",
            config_key="FRAUD_TIMEOUT_MS",
            config_value="6000",
        ),
    ],
)
def test_policy_gate_hard_denials(proposal: ActionProposal) -> None:
    """Verify PolicyGate denies out-of-bounds, unknown, and unsafe parameters."""
    gate = PolicyGate()
    res = gate.evaluate(proposal, _base_context())
    assert res.decision == PolicyVerdict("deny")


def test_policy_gate_directional_safety_invariants() -> None:
    """Verify PolicyGate blocks shrinking DB_POOL_SIZE >80% used and breaker=off."""
    gate = PolicyGate()
    ctx = _base_context()
    ctx["current_metrics"]["payment-api"] = {
        "pool_in_use": 18,
        "pool_size": 20,
        "error_rate": 0.12,
    }

    shrink_res = gate.evaluate(
        _proposal(
            "set_config",
            "payment-api",
            config_key="DB_POOL_SIZE",
            config_value="10",
        ),
        ctx,
    )
    assert shrink_res.decision == PolicyVerdict("deny")

    breaker_res = gate.evaluate(
        _proposal(
            "set_config",
            "payment-api",
            config_key="FRAUD_CIRCUIT_BREAKER",
            config_value="off",
        ),
        ctx,
    )
    assert breaker_res.decision == PolicyVerdict("deny")


@pytest.mark.parametrize(
    ("sample", "baseline", "memory_limit_mb", "expected"),
    [
        # Zero-baseline error_rate floor allows <= 0.01
        (
            {"error_rate": 0.005, "p95_ms": 40.0, "memory_mb": 100.0},
            {"error_rate": 0.0, "p95_ms": 20.0},
            512.0,
            True,
        ),
        # Exceeds 0.01 floor
        (
            {"error_rate": 0.015, "p95_ms": 25.0, "memory_mb": 100.0},
            {"error_rate": 0.0, "p95_ms": 20.0},
            512.0,
            False,
        ),
        # p95_ms at max(baseline + 25, 1.5 * baseline) = 150.0 -> healthy
        (
            {"error_rate": 0.005, "p95_ms": 150.0, "memory_mb": 100.0},
            {"error_rate": 0.01, "p95_ms": 100.0},
            512.0,
            True,
        ),
        # p95_ms above 150.0 -> unhealthy
        (
            {"error_rate": 0.005, "p95_ms": 151.0, "memory_mb": 100.0},
            {"error_rate": 0.01, "p95_ms": 100.0},
            512.0,
            False,
        ),
        # memory_mb strict < 0.8 * 512.0 (409.6)
        (
            {"error_rate": 0.0, "p95_ms": 20.0, "memory_mb": 409.6},
            {"error_rate": 0.0, "p95_ms": 20.0},
            512.0,
            False,
        ),
    ],
)
def test_validator_is_sample_healthy_formula(
    sample: dict,
    baseline: dict,
    memory_limit_mb: float,
    expected: bool,
) -> None:
    """Verify Validator.is_sample_healthy zero-baseline, p95, and memory math."""
    validator = Validator()
    assert validator.is_sample_healthy(sample, baseline, memory_limit_mb) is expected


def _seed_incident_and_action(
    db_path: Path,
    *,
    state: str,
    risk: str = "medium",
    action_status: str = "shadow_passed",
    attempt_count: int = 0,
    previous_config_json: str | None = None,
) -> tuple[int, int]:
    now = datetime.now(UTC).isoformat()
    conn = sqlite3.connect(db_path)
    try:
        cur_inc = conn.execute(
            """
            INSERT INTO incidents
                (service, state, severity, scenario_id, detected_at, resolved_at,
                 summary, attempt_count, tried_action_hashes_json, reinvestigate_count)
            VALUES ('payment-api', ?, 'high', 'bad_deploy_pool', ?, NULL,
                    'Test incident', ?, '[]', 0)
            """,
            (state, now, attempt_count),
        )
        inc_id = int(cur_inc.lastrowid)
        cur_act = conn.execute(
            """
            INSERT INTO actions
                (incident_id, type, params_json, action_hash, risk,
                 policy_decision, policy_reason, status, previous_config_json)
            VALUES (?, 'restart', '{"service":"ledger-db"}', 'hash-1', ?,
                    'allow', 'ok', ?, ?)
            """,
            (inc_id, risk, action_status, previous_config_json),
        )
        act_id = int(cur_act.lastrowid)
        conn.commit()
        return inc_id, act_id
    finally:
        conn.close()


def test_approval_endpoints_status_codes_and_high_risk_phrase(
    isolated_db_path: Path,
    resolve_db_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify /approve (409, 400 high-risk phrase, 200) and /reject Retry Gate."""
    monkeypatch.setenv("DEMO_TOKEN", "")
    control_plane_main = importlib.import_module("control_plane.main")

    with TestClient(control_plane_main.app) as client:
        db_path = resolve_db_path()

        # 409 when not AWAITING_APPROVAL
        inc_det, _ = _seed_incident_and_action(db_path, state="DETECTED")
        resp_409 = client.post(
            f"/api/incidents/{inc_det}/approve",
            json={"approver": "alice", "confirmation_phrase": None},
        )
        assert resp_409.status_code == 409

        # 400 when high-risk action omits or mistypes CONFIRM HIGH RISK
        inc_high, _ = _seed_incident_and_action(
            db_path,
            state="AWAITING_APPROVAL",
            risk="high",
        )
        resp_missing = client.post(
            f"/api/incidents/{inc_high}/approve",
            json={"approver": "alice", "confirmation_phrase": None},
        )
        assert resp_missing.status_code == 400

        resp_wrong = client.post(
            f"/api/incidents/{inc_high}/approve",
            json={"approver": "alice", "confirmation_phrase": "confirm"},
        )
        assert resp_wrong.status_code == 400

        resp_ok = client.post(
            f"/api/incidents/{inc_high}/approve",
            json={"approver": "alice", "confirmation_phrase": "CONFIRM HIGH RISK"},
        )
        assert resp_ok.status_code == 200
        assert "state" in resp_ok.json()

        # Rejection increments attempt_count / routes through Retry Gate
        inc_rej, _ = _seed_incident_and_action(
            db_path,
            state="AWAITING_APPROVAL",
            risk="medium",
            attempt_count=1,
        )
        resp_rej = client.post(
            f"/api/incidents/{inc_rej}/reject",
            json={"approver": "bob", "reason": "Too risky"},
        )
        assert resp_rej.status_code == 200
        assert resp_rej.json()["state"] in ("PLANNING", "ESCALATED")


@pytest.mark.asyncio
async def test_validation_failure_undoes_config_and_escalates(
    isolated_db_path: Path,
    resolve_db_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify validation failure undoes previous_config_json and escalates at cap."""
    monkeypatch.setenv("REPLAY_MODE", "1")
    monkeypatch.setenv("TIME_SCALE", "1000.0")
    monkeypatch.setenv("VALIDATION_WINDOW_SEC", "1")
    control_plane_main = importlib.import_module("control_plane.main")
    with TestClient(control_plane_main.app):
        pass

    db_path = resolve_db_path()
    prev_cfg = json.dumps({"version": "v1.4.0", "env": {"DB_POOL_SIZE": "2"}})
    inc_id, act_id = _seed_incident_and_action(
        db_path,
        state="VALIDATING",
        action_status="executed",
        attempt_count=2,
        previous_config_json=prev_cfg,
    )

    sm = IncidentStateMachine()
    new_state = await sm.step(inc_id)
    assert new_state == IncidentState("ESCALATED")

    conn = sqlite3.connect(db_path)
    try:
        status = conn.execute(
            "SELECT status FROM actions WHERE id = ?;",
            (act_id,),
        ).fetchone()[0]
    finally:
        conn.close()
    assert status == "undone"
