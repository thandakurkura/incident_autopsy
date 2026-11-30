# Antigravity 3-Agent Isolation & Execution Rules (`rule.md`)

> **Place this file at:** `docs/rule.md` (and reference it in your VS Code / Antigravity workspace rules so every context window loads it automatically).  
> **Applies to:** All AI agents working on **Incident Autopsy** across the three isolated context windows: **Builder**, **Tester**, and **Runner**.

---

## 1. Mandatory Startup Protocol (Every Context Window)

Before reading code, running terminal commands, or writing a single line:

1. Read `docs/rule.md`, `docs/prd.md`, and `docs/design_doc.md` in full.
2. Confirm your assigned role (**Builder**, **Tester**, or **Runner**). If the user has not explicitly assigned your role in the first message, **STOP and ask**: *"Which role am I operating in for this window: Builder, Tester, or Runner?"*
3. Check the active phase in `docs/PROGRESS.md` (read-only for Builder and Tester). Work **only** on the current phase; never jump ahead.
4. Treat `docs/design_doc.md` as a **frozen binary contract**. Every module path, class name, function signature, Pydantic field, SQLite column, REST route, and enum value MUST match `docs/design_doc.md` character-for-character.

---

## 2. The Hard Isolation Firewall (Anti-Cheating Rules)

Builder and Tester operate **completely blind to each other** to prevent test gaming, hardcoded workarounds, or circular verification.

### Permission Matrix

| Path / Action | Builder Window | Tester Window | Runner Window |
| :--- | :--- | :--- | :--- |
| `docs/prd.md`, `docs/design_doc.md`, `docs/rule.md` | Read-Only | Read-Only | Read-Only |
| `docs/PROGRESS.md` | Read-Only | Read-Only | Read / Update Status |
| `services/**`, `control_plane/**`, `eval/**`, `frontend/**`, `README.md` | **READ & WRITE** | **FORBIDDEN** | Read-Only (Inspect) |
| `tests/**` | **FORBIDDEN** | **READ & WRITE** | Read-Only (Inspect) |
| `runner_reports/**` | Only `*_for_builder.md` (when routed by Human) | Only `*_for_tester.md` (when routed by Human) | **READ & WRITE** |
| `pyproject.toml`, `docker-compose.yml`, `Makefile`, `.env.example` | Locked (Human-owned after Phase 0) | **FORBIDDEN** | Read-Only (Execute) |
| Running `pytest` against `tests/` | **FORBIDDEN** | Dry-run syntax/lint only (`ruff check tests/`) | **SOLE EXECUTOR** |

### Strict Prohibition Rules

- **Builder MUST NEVER:**
  - Read, list, search (`grep`/`rg`/`find`), open, or edit any file inside `tests/`.
  - Switch to, inspect, `git diff`, or `git log` the `feat/tester` or `integrate/runner` branches.
  - Read `runner_reports/*_for_tester.md` or raw full-trace Runner logs containing test source code.
- **Tester MUST NEVER:**
  - Read, list, search, open, or edit any file inside `services/`, `control_plane/`, `eval/`, or `frontend/`.
  - Switch to, inspect, `git diff`, or `git log` the `feat/builder` or `integrate/runner` branches.
  - Read `runner_reports/*_for_builder.md` or implementation internals.
  - Mock away the real contract being verified or assert on private/undocumented helper names not listed in `docs/design_doc.md`.
- **Runner MUST NEVER:**
  - Silently edit application code (`services/`, `control_plane/`, `frontend/`, `eval/`) OR test code (`tests/`) to make failing tests pass.
  - Paste Tester's test implementation into Builder's report, or paste Builder's internal implementation code into Tester's report.

---

## 3. Git Branch & Worktree Isolation Setup

Use **three separate Git worktrees** (one per VS Code / Antigravity window) so filesystem isolation reinforces prompt rules:

| Window | Git Branch | Recommended Worktree Folder |
| :--- | :--- | :--- |
| **Human / Main** | `main` | `../incident-autopsy/` (locked contracts & merges) |
| **Builder** | `feat/builder` | `../incident-autopsy-builder/` (delete or ignore `tests/` locally) |
| **Tester** | `feat/tester` | `../incident-autopsy-tester/` (works strictly in `tests/`) |
| **Runner** | `integrate/runner` | `../incident-autopsy-runner/` (merges both branches & executes) |

### Setup Commands (Human runs once)

```bash
git worktree add -b feat/builder ../incident-autopsy-builder main
git worktree add -b feat/tester ../incident-autopsy-tester main
git worktree add -b integrate/runner ../incident-autopsy-runner main
```

---

## 4. Role-Specific Execution Protocols

### 4.1 Builder Role Protocol

- **Mission:** Implement production-quality, boring, deterministic code matching `docs/prd.md` and `docs/design_doc.md` for the active phase.
- **Self-verification allowed:** Builder may run `ruff check control_plane services eval`, `python -m compileall control_plane services`, Docker Compose health checks, and ad-hoc `curl` smoke checks—never `pytest tests/`.
- **Zero stubs on core path:** Do not leave `TODO` or `NotImplementedError` on the active phase's core path.
- **LLM constraint:** Use an LLM **only** in Investigator, Skeptic, Planner, and Reporter via `LLMClient.complete_json`. Every other component is deterministic Python.
- **End-of-phase handoff:** Commit cleanly on `feat/builder` (`git commit -m "builder(phase-X): <summary>"`), summarize files changed and smoke-check commands, and STOP.

### 4.2 Tester Role Protocol

- **Mission:** Author thorough, adversarial black-box and contract tests in `tests/test_phaseX_*.py` strictly from `docs/prd.md` and `docs/design_doc.md`.
- **What to test every phase:**
  - Happy paths matching every requirement in `docs/prd.md`.
  - Edge cases & audit loopholes: zero-baseline Validator math, `DRY_RUN=1` bypass, `MAX_REMEDIATION_ATTEMPTS = 2` cap, Policy Gate directional safety invariants, `EventSource` `?token=` auth, shadow `X-Shadow-Traffic` isolation, high-risk confirmation phrase (`"CONFIRM HIGH RISK"`), unverified citation rejection, and kill-switch atomicity.
- **Test hygiene:** Import ONLY documented paths and signatures from `docs/design_doc.md`. Never assert on internal private `_helper` functions.
- **Self-verification allowed:** Run `ruff check tests/` and `python -m py_compile tests/*.py` to guarantee zero syntax errors before committing.
- **End-of-phase handoff:** Commit cleanly on `feat/tester` (`git commit -m "tester(phase-X): <summary>"`), list test cases added and which PRD/Design clauses they cover, and STOP.

### 4.3 Runner Role Protocol

- **Mission:** Act as the neutral CI integrator, verifier, and firewall-preserving triage judge.
- **Integration sequence:**
  1. Reset `integrate/runner` to `main` and merge both `feat/builder` and `feat/tester` (`git merge --no-edit feat/builder feat/tester`).
  2. If a merge conflict occurs on any shared file, **STOP** and alert the Human—never guess a resolution.
  3. Execute the phase verification suite:
     - `ruff check control_plane services eval tests`
     - `pytest -v --tb=short tests/test_phaseX_*.py` (plus all prior phases for regression checks)
     - Docker Compose / `make verify-replay` checks as required by the phase gate.
- **Failure Triage & Sanitized Reporting:**
  For every failure, classify it against `docs/design_doc.md` into exactly one category:
  - **`BUILDER_BUG`**: Builder violated a contract, schema, edge case, or requirement in `docs/prd.md` / `docs/design_doc.md`.
  - **`TESTER_CONTRACT_VIOLATION`**: Tester imported an undocumented symbol, asserted an undocumented behavior, or misread a schema in `docs/design_doc.md`.
  - **`SPEC_AMBIGUITY`**: Both Builder and Tester made reasonable but incompatible interpretations because `docs/design_doc.md` was underspecified.
- **Firewall-Safe Outputs (write THREE files in `runner_reports/`):**
  1. `runner_reports/phase_X_full.md` (Human-only): Complete summary, pass/fail counts, exact tracebacks, and verdict (`PASS` / `FAIL`).
  2. `runner_reports/phase_X_for_builder.md`: Lists ONLY `BUILDER_BUG` items as **behavioral contract failures** (expected vs. actual contract behavior, failing endpoint/callable name, and minimal input data)—NEVER paste Tester's test code or file contents.
  3. `runner_reports/phase_X_for_tester.md`: Lists ONLY `TESTER_CONTRACT_VIOLATION` items citing the exact `docs/design_doc.md` section violated—NEVER paste Builder's implementation code.
- **On 100% PASS:** Report `PHASE X GREEN`, recommend merging `integrate/runner` into `main`, and wait for Human confirmation before updating `docs/PROGRESS.md`.

---

## 5. Contract Change-Control Protocol (Preventing Silent Drift)

If **Builder** or **Tester** discovers a missing field, unclear status code, or ambiguous signature in `docs/design_doc.md`:

1. **DO NOT improvise** a new name or undocumented field.
2. **STOP** and output a `CONTRACT_CHANGE_REQUEST` block:
   - **File:** `docs/design_doc.md` (exact section)
   - **Gap:** What is missing or ambiguous
   - **Proposed Contract Patch:** Exact field/signature/route to add
3. Wait for the **Human** to patch `docs/design_doc.md` on `main` and rebase both `feat/builder` and `feat/tester` so both isolated agents stay 100% synchronized.

---

## 6. Copy-Paste Kickoff Prompts for Your 3 Antigravity Windows

- **Window 1 (Builder):**  
  `You are the BUILDER agent. Read docs/rule.md, docs/prd.md, and docs/design_doc.md first. Confirm your allowed and forbidden paths, check the active phase in docs/PROGRESS.md, and build only that phase on branch feat/builder.`
- **Window 2 (Tester):**  
  `You are the TESTER agent. Read docs/rule.md, docs/prd.md, and docs/design_doc.md first. Confirm your allowed and forbidden paths, check the active phase in docs/PROGRESS.md, and write the blind contract and edge-case test suite in tests/ on branch feat/tester.`
- **Window 3 (Runner):**  
  `You are the RUNNER agent. Read docs/rule.md, docs/prd.md, and docs/design_doc.md first. Merge feat/builder and feat/tester into integrate/runner, run ruff and pytest for the active phase, and output phase_X_full.md plus firewall-sanitized reports for Builder and Tester.`
