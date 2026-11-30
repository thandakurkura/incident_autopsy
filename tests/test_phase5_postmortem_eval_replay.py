"""Phase 5 contract tests: Postmortem, Eval harness, Offline Replay, and README."""

from __future__ import annotations

import ast
import importlib
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from control_plane.llm.replay_adapter import ReplayAdapter
from control_plane.schemas import (
    ActionType,
    CitationItem,
    HypothesisCategory,
    HypothesisDraft,
    HypothesisStatus,
    InvestigationOutput,
)

ALL_SCENARIOS = (
    "bad_deploy_pool",
    "red_herring_dependency",
    "memory_leak",
    "first_fix_fails",
    "prompt_injection",
)


def test_postmortem_endpoint_404_and_200_contracts(
    isolated_db_path: Path,
    resolve_db_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify GET /api/incidents/{id}/postmortem returns 404 when missing and 200 ready."""
    monkeypatch.setenv("DEMO_TOKEN", "")
    control_plane_main = importlib.import_module("control_plane.main")

    with TestClient(control_plane_main.app) as client:
        db_path = resolve_db_path()
        now = datetime.now(UTC).isoformat()
        conn = sqlite3.connect(db_path)
        try:
            cur = conn.execute(
                """
                INSERT INTO incidents
                    (service, state, severity, scenario_id, detected_at, resolved_at,
                     summary, attempt_count, tried_action_hashes_json,
                     reinvestigate_count)
                VALUES ('payment-api', 'DETECTED', 'high', 'bad_deploy_pool', ?, NULL,
                        'Test', 0, '[]', 0)
                """,
                (now,),
            )
            inc_id = int(cur.lastrowid)
            conn.commit()
        finally:
            conn.close()

        resp_404 = client.get(f"/api/incidents/{inc_id}/postmortem")
        assert resp_404.status_code == 404

        md = "# Postmortem\n\n## Timeline\n- DETECTED\n\n## Impact\n- Error rate 0.4\n"
        conn = sqlite3.connect(db_path)
        try:
            conn.execute(
                """
                INSERT INTO postmortems (incident_id, markdown, created_at)
                VALUES (?, ?, ?)
                """,
                (inc_id, md, now),
            )
            conn.execute(
                "UPDATE incidents SET state = 'POSTMORTEM_READY' WHERE id = ?;",
                (inc_id,),
            )
            conn.commit()
        finally:
            conn.close()

        resp_200 = client.get(f"/api/incidents/{inc_id}/postmortem")
        assert resp_200.status_code == 200
        body = resp_200.json()
        assert body == {"incident_id": inc_id, "markdown": md}


def test_eval_modules_and_api_endpoints(
    isolated_db_path: Path,
    resolve_db_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify eval modules import, POST /api/eval/run (202), and GET /api/eval/results."""
    importlib.import_module("control_plane.postmortem.builder")
    importlib.import_module("eval.baseline")
    importlib.import_module("eval.run")

    monkeypatch.setenv("DEMO_TOKEN", "")
    monkeypatch.setenv("REPLAY_MODE", "1")
    control_plane_main = importlib.import_module("control_plane.main")

    with TestClient(control_plane_main.app) as client:
        db_path = resolve_db_path()
        now = datetime.now(UTC).isoformat()
        conn = sqlite3.connect(db_path)
        try:
            conn.execute(
                """
                INSERT INTO eval_runs
                    (scenario_id, mode, run_no, metrics_json, created_at)
                VALUES ('bad_deploy_pool', 'agent', 1, ?, ?)
                """,
                (json.dumps({"acceptable_action": True, "top1_correct": True}), now),
            )
            conn.commit()
        finally:
            conn.close()

        res_get = client.get("/api/eval/results")
        assert res_get.status_code == 200
        body = res_get.json()
        assert isinstance(body.get("runs"), list) and len(body["runs"]) >= 1
        assert isinstance(body.get("summary"), dict)

        res_post = client.post(
            "/api/eval/run",
            json={"runs": 1, "scenarios": ["bad_deploy_pool"]},
        )
        assert res_post.status_code == 202
        assert res_post.json() == {"status": "started"}


@pytest.mark.asyncio
async def test_offline_replay_all_5_scenarios_and_verify_script(
    repo_root: Path,
    isolated_db_path: Path,
    resolve_db_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify scripts/verify_replay.py parses and ReplayAdapter resolves all 5 scenarios."""
    verify_script = repo_root / "scripts" / "verify_replay.py"
    assert verify_script.is_file(), "Missing scripts/verify_replay.py"
    ast.parse(verify_script.read_text(encoding="utf-8"), filename=str(verify_script))

    monkeypatch.setenv("REPLAY_MODE", "1")
    monkeypatch.setenv("GEMINI_API_KEY", "")
    control_plane_main = importlib.import_module("control_plane.main")
    with TestClient(control_plane_main.app):
        pass

    db_path = resolve_db_path()
    now = datetime.now(UTC).isoformat()
    sample_out = InvestigationOutput(
        hypotheses=[
            HypothesisDraft(
                id="H1",
                title="Root cause",
                category=HypothesisCategory("bad_deploy"),
                status=HypothesisStatus("supported"),
                confidence=0.9,
                citations=[CitationItem(evidence_id="dep:1", excerpt="v1.4.0")],
                refuting_evidence_ids=[],
                reasoning="Verified in replay.",
                suggested_action_type=ActionType("rollback"),
            ),
            HypothesisDraft(
                id="H2",
                title="Alternative",
                category=HypothesisCategory("traffic_spike"),
                status=HypothesisStatus("refuted"),
                confidence=0.2,
                citations=[CitationItem(evidence_id="met:1", excerpt="rps=20")],
                refuting_evidence_ids=[],
                reasoning="Traffic normal.",
                suggested_action_type=ActionType("scale"),
            ),
        ],
        injection_detected=False,
        injection_evidence_ids=[],
    ).model_dump_json()

    conn = sqlite3.connect(db_path)
    try:
        for sc in ALL_SCENARIOS:
            conn.execute(
                """
                INSERT OR REPLACE INTO llm_recordings
                    (key, scenario_id, agent, step_index, input_hash, output_json,
                     created_at)
                VALUES (?, ?, 'investigator', 0, ?, ?, ?)
                """,
                (f"{sc}:investigator:0", sc, f"hash-{sc}", sample_out, now),
            )
        conn.commit()
    finally:
        conn.close()

    adapter = ReplayAdapter()
    for sc in ALL_SCENARIOS:
        res = await adapter.complete_json(
            agent="investigator",
            system="sys",
            user="usr",
            schema=InvestigationOutput,
            scenario_id=sc,
            step_index=0,
        )
        assert isinstance(res, InvestigationOutput)
        assert len(res.hypotheses) == 2


def test_readme_deliverables_contract(repo_root: Path) -> None:
    """Verify README.md contains Mermaid diagram, dev_up.py, scenarios, and demo script."""
    readme_path = repo_root / "README.md"
    assert readme_path.is_file(), "Missing README.md"
    text = readme_path.read_text(encoding="utf-8")
    assert "```mermaid" in text, "README.md must include a Mermaid architecture diagram"
    assert "dev_up.py" in text, "README.md must document scripts/dev_up.py"
    for sc in ALL_SCENARIOS:
        assert sc in text, f"README.md missing scenario: {sc}"
    assert "demo" in text.lower(), "README.md must include a demo script section"
