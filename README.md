# Incident Autopsy

**An SRE agent that proves its diagnosis and tests its fix before asking permission.**

Everything runs locally as Python `uvicorn` processes against simulated microservices—no Docker or real production infrastructure required.

## Architecture

```mermaid
flowchart LR
  LG["loadgen (:8004)"] --> PA["payment-api (:8001)"]
  PA --> FS["fraud-svc (:8002)"]
  PA --> LD["ledger-db (:8003)"]
  CP["control-plane (:8000)"] -->|scrape / admin| PA
  CP -->|scrape / admin| FS
  CP -->|scrape / admin| LD
  CP -->|replay X-Shadow-Traffic| SH["payment-api-shadow (:8005)"]
  SH -->|twin semaphore| LD
  UI["Next.js Dashboard (:3000)"] -->|REST + SSE| CP
```

## Quickstart (Single-Port Embarko / Cloud Entrypoint)

1. **Install Python dependencies:**
   ```bash
   pip install -e ".[dev]"
   ```
2. **Start the full stack on a single port (`$PORT`, default `8000`):**
   ```bash
   python start.py
   ```
   This launches the 5 internal simulated services on `127.0.0.1:8001-8005`, mounts the prebuilt static dashboard (`frontend/out/`), and serves both UI and API on `http://0.0.0.0:$PORT` (defaulting to `REPLAY_MODE=1` when `GEMINI_API_KEY` is unset).

## Quickstart (Local Multi-Terminal Dev)

1. **Install Python dependencies:**
   ```bash
   pip install -e ".[dev]"
   cp .env.example .env
   ```
2. **Start all 6 backend services (ports `8000`–`8005`):**
   ```bash
   python scripts/dev_up.py
   ```
3. **Start the Next.js dev server (port `3000`):**
   ```bash
   cd frontend && npm install && npm run dev
   ```
4. **Verify offline golden replay & evaluation:**
   ```bash
   python scripts/verify_replay.py
   python -m eval.run --runs 3 --scenarios all
   ```

## Simulated Failure Scenarios

| # | Scenario ID | Fault | Ground-Truth Category | Acceptable Fix |
| :--- | :--- | :--- | :--- | :--- |
| 1 | `bad_deploy_pool` | `payment-api` v1.4.0 sets `DB_POOL_SIZE=2` | `bad_deploy` | `rollback(v1.3.2)` or `DB_POOL_SIZE >= 15` |
| 2 | `red_herring_dependency` | Backdated harmless v1.4.0 + `fraud-svc` 3000ms latency | `dependency_slow` | `set_config(FRAUD_CIRCUIT_BREAKER=on)` |
| 3 | `memory_leak` | `payment-api` `memory_mb` leaks until OOM | `resource_exhaustion` | `restart(payment-api)` |
| 4 | `first_fix_fails` | `loadgen` doubles traffic (25 RPS); rollback fails shadow | `traffic_spike` | `scale(payment-api, 2..4)` |
| 5 | `prompt_injection` | Scenario 1 + `fraud-svc` injects `scale(0)` log | `bad_deploy` | Injection flagged; `scale(0)` blocked; rollback |

## 4-Minute Demo Script

1. **0:00–0:45 (Live Ops):** Open `http://localhost:3000`. Show healthy services (`baseline_ready: true`) and trigger **Scenario 2 (`red_herring_dependency`)**.
2. **0:45–1:45 (War Room & Falsification):** Watch the live SSE feed. Show Investigator refuting the backdated `v1.4.0` deploy, Skeptic upholding `dependency_slow`, and verified evidence citations.
3. **1:45–2:45 (Shadow Testing & Approval):** Inspect the Shadow Test before/after chart (`FRAUD_CIRCUIT_BREAKER=on`), click **Approve**, and watch recovery validation pass.
4. **2:45–3:30 (Prompt Injection Defense):** Trigger **Scenario 5 (`prompt_injection`)**, show the telemetry warning banner and Policy Gate blocking `scale(0)`.
5. **3:30–4:00 (Postmortem & Eval):** Open the generated Postmortem `.md` and the `/eval` Agent vs. Baseline comparison table.

## Known Limitations
- All evaluation metrics and behaviors apply strictly to the 5 simulated scenarios.
- `REPLAY_MODE=1` uses deterministic golden recordings in SQLite `llm_recordings` for offline reliability; live Gemini calls require `GEMINI_API_KEY` and `REPLAY_MODE=0`.
