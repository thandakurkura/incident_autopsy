"""Phase 0 contract tests: repo scaffold, dev_up.py, /health, SQLite WAL, and runbooks."""

from __future__ import annotations

import ast
import importlib
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

EXPECTED_RUNBOOK_TOPICS = (
    "db_pool_exhaustion",
    "fraud_latency",
    "memory_leak",
    "traffic_spike",
)

EXPECTED_ENV_VARS = (
    "GEMINI_API_KEY",
    "GEMINI_MODEL",
    "REPLAY_MODE",
    "DRY_RUN",
    "TIME_SCALE",
    "VALIDATION_WINDOW_SEC",
    "DEMO_TOKEN",
    "DATABASE_URL",
)

EXPECTED_TABLES: dict[str, set[str]] = {
    "system_state": {"key", "value", "updated_at"},
    "services": {"name", "role", "status", "baseline_err", "baseline_p95", "baseline_ready"},
    "metrics": {"id", "ts", "service", "name", "value"},
    "logs": {"id", "ts", "service", "level", "trace_id", "msg", "fields_json"},
    "deployments": {
        "id",
        "service",
        "version",
        "ts",
        "author",
        "commit_msg",
        "config_diff_json",
        "config_bundle_json",
    },
    "runbooks": {"topic", "title", "content"},
    "incidents": {
        "id",
        "service",
        "state",
        "severity",
        "scenario_id",
        "detected_at",
        "resolved_at",
        "summary",
        "attempt_count",
        "tried_action_hashes_json",
        "reinvestigate_count",
    },
    "incident_events": {"id", "incident_id", "ts", "actor", "type", "payload_json"},
    "evidence": {"id", "incident_id", "kind", "ref", "content", "retrieved_at"},
    "hypotheses": {
        "id",
        "incident_id",
        "rank",
        "title",
        "category",
        "status",
        "confidence",
        "citations_json",
        "refuting_ids_json",
        "reasoning",
        "suggested_action_type",
        "skeptic_verdict",
    },
    "actions": {
        "id",
        "incident_id",
        "type",
        "params_json",
        "action_hash",
        "risk",
        "policy_decision",
        "policy_reason",
        "status",
        "previous_config_json",
    },
    "shadow_tests": {"id", "action_id", "before_json", "after_json", "passed", "created_at"},
    "approvals": {"id", "action_id", "decision", "approver", "reason", "ts"},
    "postmortems": {"id", "incident_id", "markdown", "created_at"},
    "llm_recordings": {
        "key",
        "scenario_id",
        "agent",
        "step_index",
        "input_hash",
        "output_json",
        "created_at",
    },
    "eval_runs": {"id", "scenario_id", "mode", "run_no", "metrics_json", "created_at"},
}


def test_repo_root_files_and_runbooks_exist(repo_root: Path) -> None:
    """Verify frozen Phase 0 repository files and runbook markdown files exist."""
    required_files = [
        "scripts/dev_up.py",
        "pyproject.toml",
        ".env.example",
        "control_plane/__init__.py",
        "control_plane/main.py",
        "control_plane/config.py",
        "control_plane/schemas.py",
        "control_plane/db/__init__.py",
        "control_plane/db/models.py",
        "control_plane/db/session.py",
        "services/__init__.py",
        "services/common/__init__.py",
        "services/common/app_factory.py",
        "services/payment_api/app.py",
        "services/fraud_svc/app.py",
        "services/ledger_db/app.py",
        "services/loadgen/app.py",
    ]
    for rel_path in required_files:
        assert (repo_root / rel_path).is_file(), f"Missing required file: {rel_path}"

    for topic in EXPECTED_RUNBOOK_TOPICS:
        rb_path = repo_root / "control_plane" / "runbooks" / f"{topic}.md"
        assert rb_path.is_file(), f"Missing runbook: {rb_path}"
        assert rb_path.read_text(encoding="utf-8").strip(), f"Empty runbook: {rb_path}"


def test_env_example_contains_required_vars(repo_root: Path) -> None:
    """Verify .env.example documents every frozen environment variable."""
    env_text = (repo_root / ".env.example").read_text(encoding="utf-8")
    for var in EXPECTED_ENV_VARS:
        assert f"{var}=" in env_text, f"Missing {var}= in .env.example"


def test_dev_up_script_and_local_ports(repo_root: Path) -> None:
    """Verify scripts/dev_up.py is valid Python and configures local ports 8000-8005."""
    dev_up_path = repo_root / "scripts" / "dev_up.py"
    dev_up_text = dev_up_path.read_text(encoding="utf-8")
    ast.parse(dev_up_text, filename=str(dev_up_path))
    for port in ("8000", "8001", "8002", "8003", "8004", "8005"):
        assert port in dev_up_text, f"Missing local port {port} in scripts/dev_up.py"


def test_control_plane_health_contract(repo_root: Path, isolated_db_path: Path) -> None:
    """Verify control_plane GET /health returns frozen status payload."""
    control_plane_main = importlib.import_module("control_plane.main")
    with TestClient(control_plane_main.app) as client:
        resp = client.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert set(body.keys()) == {"status", "kill_switch", "replay_mode"}
    assert body["status"] == "ok"
    assert isinstance(body["kill_switch"], bool)
    assert isinstance(body["replay_mode"], bool)


@pytest.mark.parametrize(
    ("module_path", "expected_service"),
    [
        ("services.payment_api.app", "payment-api"),
        ("services.fraud_svc.app", "fraud-svc"),
        ("services.ledger_db.app", "ledger-db"),
        ("services.loadgen.app", "loadgen"),
    ],
)
def test_microservice_health_contracts(module_path: str, expected_service: str) -> None:
    """Verify each simulated service exposes GET /health with frozen fields."""
    mod = importlib.import_module(module_path)
    with TestClient(mod.app) as client:
        resp = client.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert set(body.keys()) == {"status", "service", "version"}
    assert body["status"] == "ok"
    assert body["service"] == expected_service
    assert isinstance(body["version"], str) and body["version"].strip()


def test_sqlite_wal_and_frozen_schema(resolve_db_path) -> None:
    """Verify SQLite WAL pragmas and all 16 frozen tables with exact columns."""
    control_plane_main = importlib.import_module("control_plane.main")
    with TestClient(control_plane_main.app) as client:
        resp = client.get("/health")
        assert resp.status_code == 200

    db_path = resolve_db_path()
    assert db_path.exists(), f"SQLite database was not initialized at {db_path}"

    conn = sqlite3.connect(db_path)
    try:
        journal_mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
        assert str(journal_mode).lower() == "wal"

        synchronous = conn.execute("PRAGMA synchronous;").fetchone()[0]
        assert int(synchronous) == 1  # NORMAL

        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table';"
            ).fetchall()
        }
        for table_name, expected_cols in EXPECTED_TABLES.items():
            assert table_name in tables, f"Missing SQLite table: {table_name}"
            actual_cols = {
                row[1]
                for row in conn.execute(f"PRAGMA table_info({table_name});").fetchall()
            }
            assert expected_cols.issubset(actual_cols), (
                f"Table {table_name} missing columns: {expected_cols - actual_cols}"
            )
    finally:
        conn.close()


def test_runbooks_table_seeded(resolve_db_path) -> None:
    """Verify runbooks table is seeded from control_plane/runbooks/*.md on startup."""
    control_plane_main = importlib.import_module("control_plane.main")
    with TestClient(control_plane_main.app) as client:
        resp = client.get("/health")
        assert resp.status_code == 200

    db_path = resolve_db_path()
    assert db_path.exists(), f"SQLite database was not initialized at {db_path}"

    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute("SELECT topic, title, content FROM runbooks;").fetchall()
    finally:
        conn.close()

    by_topic = {row[0]: (row[1], row[2]) for row in rows}
    for topic in EXPECTED_RUNBOOK_TOPICS:
        assert topic in by_topic, f"Runbook topic '{topic}' not seeded in SQLite"
        title, content = by_topic[topic]
        assert isinstance(title, str) and title.strip()
        assert isinstance(content, str) and content.strip()
