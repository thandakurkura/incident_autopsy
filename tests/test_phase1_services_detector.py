"""Phase 1 contract tests: microservices, twin semaphore, /admin/*, Detector, and scenarios."""

from __future__ import annotations

import importlib
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

EXPECTED_METRICS_KEYS = {
    "rps",
    "error_rate",
    "p50_ms",
    "p95_ms",
    "memory_mb",
    "pool_in_use",
    "pool_size",
    "replicas",
    "version",
}


@pytest.mark.parametrize(
    "module_path",
    [
        "services.payment_api.app",
        "services.fraud_svc.app",
        "services.ledger_db.app",
    ],
)
def test_microservice_metrics_contract(module_path: str) -> None:
    """Verify GET /metrics returns the frozen telemetry schema."""
    mod = importlib.import_module(module_path)
    with TestClient(mod.app) as client:
        resp = client.get("/metrics")
    assert resp.status_code == 200
    body = resp.json()
    assert EXPECTED_METRICS_KEYS.issubset(body.keys())
    assert isinstance(body["rps"], (int, float))
    assert isinstance(body["error_rate"], (int, float))
    assert isinstance(body["p50_ms"], (int, float))
    assert isinstance(body["p95_ms"], (int, float))
    assert isinstance(body["memory_mb"], (int, float))
    assert isinstance(body["pool_in_use"], int)
    assert isinstance(body["pool_size"], int)
    assert isinstance(body["replicas"], int) and body["replicas"] >= 1
    assert isinstance(body["version"], str) and body["version"].strip()


@pytest.mark.parametrize(
    "module_path",
    [
        "services.payment_api.app",
        "services.fraud_svc.app",
        "services.ledger_db.app",
    ],
)
def test_microservice_admin_config_restart_state_fault(module_path: str) -> None:
    """Verify /admin/config, /admin/state, /admin/restart, and /admin/fault contracts."""
    mod = importlib.import_module(module_path)
    with TestClient(mod.app) as client:
        cfg_resp = client.post(
            "/admin/config",
            json={"version": "v1.9.9", "env": {"DB_POOL_SIZE": "16"}},
        )
        assert cfg_resp.status_code == 200
        cfg_body = cfg_resp.json()
        assert cfg_body["applied"] is True
        assert cfg_body["version"] == "v1.9.9"
        requested_env = {"DB_POOL_SIZE": "16"}
        assert isinstance(cfg_body["env"], dict)
        for key, value in requested_env.items():
            assert cfg_body["env"].get(key) == value

        metrics_after_cfg = client.get("/metrics").json()
        assert metrics_after_cfg["version"] == "v1.9.9"

        state_resp = client.post("/admin/state", json={"memory_mb": 420.5})
        assert state_resp.status_code == 200
        state_body = state_resp.json()
        assert state_body["updated"] is True
        assert state_body["memory_mb"] == pytest.approx(420.5)

        metrics_after_state = client.get("/metrics").json()
        assert metrics_after_state["memory_mb"] == pytest.approx(420.5)

        restart_resp = client.post("/admin/restart")
        assert restart_resp.status_code == 200
        restart_body = restart_resp.json()
        assert restart_body["restarted"] is True
        assert isinstance(restart_body["memory_mb"], (int, float))
        assert restart_body["memory_mb"] < 420.5

        fault_resp = client.post(
            "/admin/fault",
            json={"fault_type": "latency", "params": {"delay_ms": 50}},
        )
        assert fault_resp.status_code == 200
        assert isinstance(fault_resp.json()["fault_active"], bool)


def test_payment_api_recent_requests_contract() -> None:
    """Verify payment-api GET /admin/recent-requests respects limit and 500 cap."""
    mod = importlib.import_module("services.payment_api.app")
    with TestClient(mod.app) as client:
        resp = client.get("/admin/recent-requests", params={"limit": 500})
        assert resp.status_code == 200
        body = resp.json()
        assert "requests" in body
        assert isinstance(body["requests"], list)
        assert len(body["requests"]) <= 500
        for item in body["requests"]:
            assert {"ts", "method", "path", "payload"}.issubset(item.keys())


def test_loadgen_admin_load_contract() -> None:
    """Verify loadgen POST /admin/load accepts rps and duration_sec."""
    mod = importlib.import_module("services.loadgen.app")
    with TestClient(mod.app) as client:
        resp_timed = client.post("/admin/load", json={"rps": 25, "duration_sec": 5})
        assert resp_timed.status_code == 200
        assert resp_timed.json()["rps"] == 25

        resp_indefinite = client.post("/admin/load", json={"rps": 10, "duration_sec": None})
        assert resp_indefinite.status_code == 200
        assert resp_indefinite.json()["rps"] == 10


def test_ledger_db_shadow_traffic_isolation() -> None:
    """Verify X-Shadow-Traffic: true requests do not pollute production /metrics."""
    mod = importlib.import_module("services.ledger_db.app")
    with TestClient(mod.app) as client:
        before = client.get("/metrics").json()
        for _ in range(5):
            shadow_resp = client.get("/health", headers={"X-Shadow-Traffic": "true"})
            assert shadow_resp.status_code == 200
        after = client.get("/metrics").json()
    assert after["rps"] == pytest.approx(before["rps"])
    assert after["error_rate"] == pytest.approx(before["error_rate"])
    assert after["pool_in_use"] == before["pool_in_use"]


def test_detector_triggers_on_3_consecutive_error_windows() -> None:
    """Detector triggers when last 3 consecutive windows have error_rate > 0.05."""
    from control_plane.detector.engine import Detector

    detector = Detector()
    baseline = {"error_rate": 0.005, "p95_ms": 40.0, "baseline_ready": True}
    windows = [
        {"error_rate": 0.01, "p95_ms": 42.0},
        {"error_rate": 0.06, "p95_ms": 45.0},
        {"error_rate": 0.08, "p95_ms": 46.0},
        {"error_rate": 0.12, "p95_ms": 48.0},
    ]
    result = detector.evaluate_window("payment-api", windows, baseline, active_incident=False)
    assert isinstance(result, dict)


def test_detector_triggers_on_3_consecutive_p95_windows() -> None:
    """Detector triggers when last 3 consecutive windows have p95_ms > 3.0 * baseline_p95."""
    from control_plane.detector.engine import Detector

    detector = Detector()
    baseline = {"error_rate": 0.005, "p95_ms": 40.0, "baseline_ready": True}
    windows = [
        {"error_rate": 0.0, "p95_ms": 125.0},
        {"error_rate": 0.0, "p95_ms": 130.0},
        {"error_rate": 0.0, "p95_ms": 140.0},
    ]
    result = detector.evaluate_window("payment-api", windows, baseline, active_incident=False)
    assert isinstance(result, dict)


@pytest.mark.parametrize(
    ("windows", "baseline", "active_incident"),
    [
        # Only 2 consecutive bad windows at the tail
        (
            [
                {"error_rate": 0.15, "p95_ms": 40.0},
                {"error_rate": 0.01, "p95_ms": 40.0},
                {"error_rate": 0.12, "p95_ms": 40.0},
                {"error_rate": 0.14, "p95_ms": 40.0},
            ],
            {"error_rate": 0.005, "p95_ms": 40.0, "baseline_ready": True},
            False,
        ),
        # Boundary: error_rate == 0.05 (must be strictly > 0.05) and p95 == 3.0 * baseline
        (
            [
                {"error_rate": 0.05, "p95_ms": 120.0},
                {"error_rate": 0.05, "p95_ms": 120.0},
                {"error_rate": 0.05, "p95_ms": 120.0},
            ],
            {"error_rate": 0.005, "p95_ms": 40.0, "baseline_ready": True},
            False,
        ),
        # Fewer than 3 windows
        (
            [
                {"error_rate": 0.50, "p95_ms": 500.0},
                {"error_rate": 0.50, "p95_ms": 500.0},
            ],
            {"error_rate": 0.005, "p95_ms": 40.0, "baseline_ready": True},
            False,
        ),
        # baseline_ready is False
        (
            [
                {"error_rate": 0.30, "p95_ms": 200.0},
                {"error_rate": 0.30, "p95_ms": 200.0},
                {"error_rate": 0.30, "p95_ms": 200.0},
            ],
            {"error_rate": 0.005, "p95_ms": 40.0, "baseline_ready": False},
            False,
        ),
        # active_incident is True
        (
            [
                {"error_rate": 0.30, "p95_ms": 200.0},
                {"error_rate": 0.30, "p95_ms": 200.0},
                {"error_rate": 0.30, "p95_ms": 200.0},
            ],
            {"error_rate": 0.005, "p95_ms": 40.0, "baseline_ready": True},
            True,
        ),
    ],
)
def test_detector_non_trigger_guards(
    windows: list[dict],
    baseline: dict,
    active_incident: bool,
) -> None:
    """Verify Detector non-trigger guards (consecutive, strict >, baseline_ready, active)."""
    from control_plane.detector.engine import Detector

    detector = Detector()
    result = detector.evaluate_window(
        "payment-api",
        windows,
        baseline,
        active_incident=active_incident,
    )
    assert result is None


def test_control_plane_reset_services_metrics_logs_and_scenarios(
    isolated_db_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify reset (<10s, baseline_ready=True), services, metrics, logs, and scenarios."""
    monkeypatch.setenv("DEMO_TOKEN", "")
    control_plane_main = importlib.import_module("control_plane.main")

    with TestClient(control_plane_main.app) as client:
        t0 = time.monotonic()
        reset_resp = client.post("/api/scenarios/reset")
        elapsed = time.monotonic() - t0
        assert reset_resp.status_code == 200
        assert elapsed < 10.0
        assert reset_resp.json() == {"status": "reset", "baseline_ready": True}

        services_resp = client.get("/api/services")
        assert services_resp.status_code == 200
        services = services_resp.json()
        assert isinstance(services, list) and len(services) >= 1
        for svc in services:
            assert {"name", "status", "baseline_ready", "metrics"}.issubset(svc.keys())
            assert svc["baseline_ready"] is True

        metrics_resp = client.get(
            "/api/metrics",
            params={"service": "payment-api", "metric": "error_rate", "window": 60},
        )
        assert metrics_resp.status_code == 200
        assert isinstance(metrics_resp.json().get("points"), list)

        logs_resp = client.get(
            "/api/logs",
            params={"service": "payment-api", "limit": 50},
        )
        assert logs_resp.status_code == 200
        assert isinstance(logs_resp.json().get("logs"), list)

        unknown_resp = client.post("/api/scenarios/nonexistent_scenario_xyz/start")
        assert unknown_resp.status_code == 404

        for scenario_id in ("bad_deploy_pool", "memory_leak"):
            start_resp = client.post(f"/api/scenarios/{scenario_id}/start")
            assert start_resp.status_code == 200
            assert start_resp.json() == {"scenario_id": scenario_id, "status": "started"}
