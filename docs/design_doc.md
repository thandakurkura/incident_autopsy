# Incident Autopsy — Technical Design & Frozen Interface Contract (`design_doc.md`)

> **CRITICAL FOR ISOLATED AGENTS:** This file is the **Single Source of Truth (SSOT)** shared by **Builder**, **Tester**, and **Runner**. Because Builder and Tester never read each other's code, every module path, class name, function signature, Pydantic field, REST route, SQLite column, and enum value defined here is **FROZEN**. Neither Builder nor Tester may invent, rename, or alter these contracts without a human-approved patch to this document.

---

## 1. Repository Layout & Strict Ownership Map

| Path | Owner | Read Access | Purpose |
| :--- | :--- | :--- | :--- |
| `docs/prd.md`, `docs/design_doc.md`, `docs/rule.md` | **Human** | All (Read-Only) | Frozen contracts & agent rules |
| `docs/PROGRESS.md` | **Human / Runner** | All (Read-Only for Builder/Tester) | Phase status & active milestone |
| `pyproject.toml`, `requirements.txt`, `docker-compose.yml`, `Makefile`, `.env.example` | **Human** (or Phase 0 Builder, then locked) | All (Read-Only after Phase 0) | Prevents dependency/config merge collisions |
| `services/**`, `control_plane/**`, `eval/**`, `frontend/**`, `README.md` | **Builder** | Builder & Runner ONLY | Application code, services, UI, eval |
| `tests/**` | **Tester** | Tester & Runner ONLY | All unit, contract & integration tests |
| `runner_reports/**` | **Runner** | Runner & Human ONLY (sanitized excerpts routed to Builder/Tester) | Integration test logs & failure triage |

### Exact Directory Tree

```text
incident-autopsy/
  docs/
    prd.md
    design_doc.md
    rule.md
    PROGRESS.md
  docker-compose.yml
  Makefile
  pyproject.toml
  .env.example
  README.md
  services/
    __init__.py
    common/
      __init__.py
      app_factory.py
      logging_utils.py
      metrics_store.py
    payment_api/
      __init__.py
      app.py
    fraud_svc/
      __init__.py
      app.py
    ledger_db/
      __init__.py
      app.py
    loadgen/
      __init__.py
      app.py
  control_plane/
    __init__.py
    main.py
    config.py
    schemas.py               # FROZEN Pydantic v2 models (Section 3)
    db/
      __init__.py
      models.py              # FROZEN SQLAlchemy 2.0 ORM tables (Section 2)
      session.py
    collector/
      __init__.py
      scraper.py
      log_ingest.py
    detector/
      __init__.py
      engine.py
    orchestrator/
      __init__.py
      state_machine.py
    agents/
      __init__.py
      investigator.py
      skeptic.py
      planner.py
      reporter.py
    tools/
      __init__.py
      investigator_tools.py
    verifier/
      __init__.py
      evidence_verifier.py
    policy/
      __init__.py
      gate.py
    shadow/
      __init__.py
      tester.py
    executor/
      __init__.py
      runner.py
    validator/
      __init__.py
      checker.py
    llm/
      __init__.py
      client.py
      gemini_adapter.py
      replay_adapter.py
    env_controller/
      __init__.py
      controller.py
    postmortem/
      __init__.py
      builder.py
    runbooks/
      db_pool_exhaustion.md
      fraud_latency.md
      memory_leak.md
      traffic_spike.md
    scenarios/
      __init__.py
      definitions.py
      runner.py
  eval/
    __init__.py
    run.py
    baseline.py
  frontend/                  # Next.js 14 App Router
  tests/                     # Owned exclusively by Tester
    conftest.py
    test_phase0_scaffold.py
    test_phase1_services_detector.py
    test_phase2_state_machine_verifier.py
    test_phase3_policy_executor_validator.py
    test_phase4_shadow_scenarios.py
    test_phase5_postmortem_eval_replay.py
  runner_reports/            # Owned exclusively by Runner
```

---

## 2. Frozen SQLite Schema (`control_plane/db/models.py`)

**Single-Writer Rule:** Only `control_plane` opens SQLite (using `aiosqlite`, `PRAGMA journal_mode=WAL`, `PRAGMA busy_timeout=5000`, `PRAGMA synchronous=NORMAL`, and a process-wide `asyncio.Lock` for batch writes). Microservice containers NEVER touch the SQLite file.

| Table | Exact Columns & Types | Notes / Constraints |
| :--- | :--- | :--- |
| `system_state` | `key TEXT PK`, `value TEXT`, `updated_at TEXT` | Stores `kill_switch` (`"0"` / `"1"`) |
| `services` | `name TEXT PK`, `role TEXT`, `status TEXT`, `baseline_err REAL`, `baseline_p95 REAL`, `baseline_ready INTEGER` | `baseline_ready` is `0` or `1` |
| `metrics` | `id INTEGER PK`, `ts TEXT`, `service TEXT`, `name TEXT`, `value REAL` | Index on `(service, name, ts)` |
| `logs` | `id INTEGER PK`, `ts TEXT`, `service TEXT`, `level TEXT`, `trace_id TEXT`, `msg TEXT`, `fields_json TEXT` | Stable evidence ID: `log:{id}` |
| `deployments` | `id INTEGER PK`, `service TEXT`, `version TEXT`, `ts TEXT`, `author TEXT`, `commit_msg TEXT`, `config_diff_json TEXT`, `config_bundle_json TEXT` | Stable evidence ID: `dep:{id}` |
| `runbooks` | `topic TEXT PK`, `title TEXT`, `content TEXT` | Seeded from `control_plane/runbooks/*.md`; ID: `rb:{topic}` |
| `incidents` | `id INTEGER PK`, `service TEXT`, `state TEXT`, `severity TEXT`, `scenario_id TEXT NULL`, `detected_at TEXT`, `resolved_at TEXT NULL`, `summary TEXT`, `attempt_count INTEGER DEFAULT 0`, `tried_action_hashes_json TEXT DEFAULT '[]'`, `reinvestigate_count INTEGER DEFAULT 0` | Enforces max 1 active incident per service |
| `incident_events` | `id INTEGER PK`, `incident_id INTEGER FK`, `ts TEXT`, `actor TEXT`, `type TEXT`, `payload_json TEXT` | Append-only audit log & SSE `Last-Event-ID` source |
| `evidence` | `id TEXT PK`, `incident_id INTEGER FK`, `kind TEXT`, `ref TEXT`, `content TEXT`, `retrieved_at TEXT` | Kinds: `log`, `metric`, `deployment`, `dependency`, `runbook` |
| `hypotheses` | `id TEXT PK`, `incident_id INTEGER FK`, `rank INTEGER`, `title TEXT`, `category TEXT`, `status TEXT`, `confidence REAL`, `citations_json TEXT`, `refuting_ids_json TEXT`, `reasoning TEXT`, `suggested_action_type TEXT`, `skeptic_verdict TEXT NULL` | `citations_json` holds list of `CitationItem` |
| `actions` | `id INTEGER PK`, `incident_id INTEGER FK`, `type TEXT`, `params_json TEXT`, `action_hash TEXT`, `risk TEXT`, `policy_decision TEXT`, `policy_reason TEXT`, `status TEXT`, `previous_config_json TEXT NULL` | `status`: `proposed`, `denied`, `shadow_passed`, `shadow_failed`, `approved`, `rejected`, `executed`, `dry_run`, `undone` |
| `shadow_tests` | `id INTEGER PK`, `action_id INTEGER FK`, `before_json TEXT`, `after_json TEXT`, `passed INTEGER`, `created_at TEXT` | `passed`: `0` or `1` |
| `approvals` | `id INTEGER PK`, `action_id INTEGER FK`, `decision TEXT`, `approver TEXT`, `reason TEXT NULL`, `ts TEXT` | `decision`: `approved` or `rejected` |
| `postmortems` | `id INTEGER PK`, `incident_id INTEGER FK UNIQUE`, `markdown TEXT`, `created_at TEXT` | One per completed incident |
| `llm_recordings` | `key TEXT PK`, `scenario_id TEXT NULL`, `agent TEXT`, `step_index INTEGER NULL`, `input_hash TEXT`, `output_json TEXT`, `created_at TEXT` | Replay lookup checks `(scenario_id, agent, step_index)` first |
| `eval_runs` | `id INTEGER PK`, `scenario_id TEXT`, `mode TEXT`, `run_no INTEGER`, `metrics_json TEXT`, `created_at TEXT` | `mode`: `agent` or `baseline` |

---

## 3. Frozen Pydantic v2 Schemas (`control_plane/schemas.py`)

**Flat Schema Rule:** All LLM structured-output models MUST avoid `Any`, recursive types, or nested `Union` fields so Gemini `response_schema` validates cleanly without SDK errors.

### 3.1 Enums

- **`IncidentState`**: `DETECTED`, `INVESTIGATING`, `VERIFYING`, `SKEPTIC_REVIEW`, `PLANNING`, `SHADOW_TESTING`, `AWAITING_APPROVAL`, `REMEDIATING`, `VALIDATING`, `RESOLVED`, `POSTMORTEM_READY`, `DRY_RUN_COMPLETE`, `ESCALATED`
- **`HypothesisCategory`**: `bad_deploy`, `config_change`, `dependency_slow`, `resource_exhaustion`, `traffic_spike`, `unknown`
- **`HypothesisStatus`**: `supported`, `refuted`, `untested`
- **`SkepticVerdict`**: `upheld`, `weakened`, `refuted`
- **`ActionType`**: `rollback`, `restart`, `scale`, `set_config`, `escalate`
- **`RiskTier`**: `low`, `medium`, `high`
- **`PolicyVerdict`**: `allow`, `deny`

### 3.2 Core Models (Exact Field Names)

```python
class CitationItem(BaseModel):
    evidence_id: str          # e.g. "log:1842", "dep:17", "met:payment-api:error_rate:1"
    excerpt: str              # exact/normalized substring for logs; key fact for metrics/deps

class HypothesisDraft(BaseModel):
    id: str                   # e.g. "H1"
    title: str
    category: HypothesisCategory
    status: HypothesisStatus
    confidence: float         # 0.0 to 1.0
    citations: list[CitationItem]
    refuting_evidence_ids: list[str]
    reasoning: str            # <= 60 words
    suggested_action_type: ActionType

class InvestigationOutput(BaseModel):
    hypotheses: list[HypothesisDraft]   # 2 to 4 items
    injection_detected: bool
    injection_evidence_ids: list[str]

class SkepticOutput(BaseModel):
    target_hypothesis_id: str
    verdict: SkepticVerdict
    counter_citations: list[CitationItem]
    alternative_explanation: str

class ActionProposal(BaseModel):
    action_type: ActionType
    service: str
    target_version: str | None = None
    replicas: int | None = None
    config_key: str | None = None
    config_value: str | None = None
    reason: str | None = None
    rationale: str
    expected_effect: str
    rollback_plan: str

class PlannerOutput(BaseModel):
    primary: ActionProposal
    fallback: ActionProposal

class PolicyResult(BaseModel):
    decision: PolicyVerdict
    risk: RiskTier
    reason: str
    requires_confirmation_phrase: bool

class ShadowMetrics(BaseModel):
    rps: float
    error_rate: float
    p95_ms: float
    memory_mb: float

class ShadowTestResult(BaseModel):
    passed: bool
    before: ShadowMetrics
    after: ShadowMetrics
    reason: str
```

---

## 4. Frozen Internal Python Callables (For Blind Unit Testing)

Tester imports and unit-tests these exact symbols directly. Builder MUST implement these exact signatures:

1. **`control_plane.verifier.evidence_verifier.EvidenceVerifier`**
   - `verify_hypotheses(incident_id: int, hypotheses: list[HypothesisDraft], retrieved_evidence: dict[str, str]) -> tuple[list[HypothesisDraft], list[str]]`
   - Returns `(verified_hypotheses, failure_reasons)`.
   - Rule: For `log:*` IDs, normalize whitespace and case before checking `excerpt in content`. For `met:*`, `dep:*`, `rb:*`, `dephealth:*`, verify ID exists in `retrieved_evidence` and `excerpt` is non-empty.
2. **`control_plane.policy.gate.PolicyGate`**
   - `evaluate(proposal: ActionProposal, context: dict) -> PolicyResult`
   - `context` keys: `known_services: set[str]`, `deployment_versions: dict[str, set[str]]`, `current_replicas: dict[str, int]`, `current_metrics: dict[str, dict]`.
   - Must enforce all allowlist rules + directional invariants (`pool_in_use / pool_size > 0.8` blocks shrinking `DB_POOL_SIZE`; `error_rate > 0.05` blocks `FRAUD_CIRCUIT_BREAKER=off`).
   - High-risk actions (`restart` on `ledger-db`) set `requires_confirmation_phrase = True` (required phrase: `"CONFIRM HIGH RISK"`).
3. **`control_plane.detector.engine.Detector`**
   - `evaluate_window(service: str, windows: list[dict], baseline: dict, active_incident: bool) -> dict | None`
   - Triggers when last 3 consecutive windows have `error_rate > 0.05` OR `p95_ms > 3.0 * baseline["p95_ms"]`, and `active_incident` is `False` and `baseline["baseline_ready"]` is `True`.
4. **`control_plane.validator.checker.Validator`**
   - `is_sample_healthy(sample: dict, baseline: dict, memory_limit_mb: float = 512.0) -> bool`
   - Formula: `sample["error_rate"] <= max(0.01, 1.5 * baseline["error_rate"])` AND `sample["p95_ms"] <= max(baseline["p95_ms"] + 25.0, 1.5 * baseline["p95_ms"])` AND `sample["memory_mb"] < 0.8 * memory_limit_mb`.
5. **`control_plane.orchestrator.state_machine.IncidentStateMachine`**
   - `async def step(incident_id: int) -> IncidentState` (advances one persisted state idempotently).
   - `async def resume_active_incidents() -> list[int]` (re-enters all non-terminal incidents after restart).
   - Must respect `MAX_REMEDIATION_ATTEMPTS = 2`, `DRY_RUN=1` → `DRY_RUN_COMPLETE`, and `system_state["kill_switch"] == "1"`.
6. **`control_plane.llm.client.LLMClient` & `ReplayAdapter`**
   - `async def complete_json(self, agent: str, system: str, user: str, schema: type[BaseModel], scenario_id: str | None = None, step_index: int | None = None) -> BaseModel`
   - `ReplayAdapter` resolves by `(scenario_id, agent, step_index)` first, then canonicalized `input_hash`.

---

## 5. Frozen REST & Admin API Contracts

### 5.1 Microservice Endpoints (`payment-api`, `fraud-svc`, `ledger-db`)

| Method & Path | Request Body | Response (`200 OK`) |
| :--- | :--- | :--- |
| `GET /health` | None | `{"status": "ok", "service": "<name>", "version": "<ver>"}` |
| `GET /metrics` | None | `{"rps": float, "error_rate": float, "p50_ms": float, "p95_ms": float, "memory_mb": float, "pool_in_use": int, "pool_size": int, "replicas": int, "version": str}` |
| `POST /admin/config` | `{"version": str, "env": dict[str, str]}` | `{"applied": true, "version": str, "env": dict}` |
| `POST /admin/restart` | None | `{"restarted": true, "memory_mb": float}` |
| `POST /admin/fault` | `{"fault_type": str, "params": dict}` | `{"fault_active": bool}` |
| `POST /admin/state` | `{"memory_mb": float}` | `{"updated": true, "memory_mb": float}` |
| `GET /admin/recent-requests` | Query `?limit=500` | `{"requests": [{"ts": str, "method": str, "path": str, "payload": dict}]}` (`payment-api` only) |

**Shadow Header Contract:** Every request from Shadow Tester includes `X-Shadow-Traffic: true`. `ledger-db` uses an isolated twin semaphore for tagged requests and excludes them from production `/metrics`.

**Loadgen Endpoint (`loadgen`):**
- `POST /admin/load` with `{"rps": int, "duration_sec": int | null}` → `{"rps": int}` (used by Scenario 4 to double traffic).

### 5.2 Control Plane REST & SSE Endpoints (`http://localhost:8000`)

Auth: Optional shared token `DEMO_TOKEN` passed via `Authorization: Bearer <token>` on REST calls OR `?token=<token>` query param on `GET /api/incidents/{id}/stream` (so native `EventSource` works cleanly). CORS allows `http://localhost:3000`.

| Method & Path | Request / Query | Response |
| :--- | :--- | :--- |
| `GET /health` | None | `{"status": "ok", "kill_switch": bool, "replay_mode": bool}` |
| `POST /api/scenarios/{id}/start` | None | `200`: `{"scenario_id": str, "status": "started"}` (`404` if unknown) |
| `POST /api/scenarios/reset` | None | `200`: `{"status": "reset", "baseline_ready": true}` (completes `< 10s`) |
| `GET /api/services` | None | `200`: `[{"name": str, "status": str, "baseline_ready": bool, "metrics": dict}]` |
| `GET /api/metrics` | `?service=&metric=&window=60` | `200`: `{"points": [{"ts": str, "value": float}]}` |
| `GET /api/logs` | `?service=&level=&limit=50` | `200`: `{"logs": [...]}` |
| `GET /api/incidents` | None | `200`: `{"incidents": [...]}` |
| `GET /api/incidents/{id}` | None | `200`: full incident, hypotheses, evidence, actions, shadow_tests, approvals |
| `POST /api/incidents/{id}/approve` | `{"approver": str, "confirmation_phrase": str | null}` | `200`: `{"state": str}` (`400` if high-risk phrase missing/wrong; `409` if not `AWAITING_APPROVAL`) |
| `POST /api/incidents/{id}/reject` | `{"approver": str, "reason": str}` | `200`: `{"state": str}` |
| `GET /api/incidents/{id}/postmortem` | None | `200`: `{"incident_id": int, "markdown": str}` (`404` if not ready) |
| `GET /api/incidents/{id}/stream` | Header `Last-Event-ID` or `?last_event_id=` | `text/event-stream` (`X-Accel-Buffering: no`), replays missed `incident_events` |
| `POST /api/eval/run` | `{"runs": int, "scenarios": list[str]}` | `202`: `{"status": "started"}` |
| `GET /api/eval/results` | None | `200`: `{"runs": [...], "summary": dict}` |
| `POST /api/kill-switch` | None | `200`: `{"kill_switch": true}` |
| `POST /api/kill-switch/reset` | None | `200`: `{"kill_switch": false}` |
| `GET /api/debug/state` | None | `200`: active incidents, kill-switch, env flags (`TIME_SCALE`, `DRY_RUN`, `REPLAY_MODE`) |

---

## 6. Timing, `TIME_SCALE` & Determinism Contract

- **`TIME_SCALE`** (float, default `1.0`; eval default `10.0`): Divides **wait/window durations only** (`detector_window_sec = 5 / TIME_SCALE`, `settle_sec = 5 / TIME_SCALE`, `shadow_replay_sec = 20 / TIME_SCALE`). It NEVER alters stored ISO-8601 timestamps.
- **Scenario 2 History Seeding:** `POST /api/scenarios/red_herring_dependency/start` inserts a backdated deployment row (`ts = now - 7 minutes`, harmless log-format diff) and 60s of synthetic healthy baseline metrics directly into SQLite, then injects the `fraud-svc` 3000ms latency fault within 2 seconds. Zero 5-minute sleeps.
- **Environment Variables (`.env.example`):** `GEMINI_API_KEY`, `GEMINI_MODEL`, `REPLAY_MODE=0`, `DRY_RUN=0`, `TIME_SCALE=1.0`, `VALIDATION_WINDOW_SEC=30`, `DEMO_TOKEN=demo-secret`, `DATABASE_URL=sqlite+aiosqlite:///./data/autopsy.db`.
